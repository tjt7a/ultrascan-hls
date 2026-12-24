#!/usr/bin/env python3
"""anml2hls: compile homogeneous (STE-only) ANML automata to Vitis HLS C++.

The generated code plugs into kernel/krnl_automata.cpp, a compiled-automaton
version of the ReLev dataflow kernel. The automaton's enable bits are a
loop-carried variable of an II=1 loop, so one loop iteration is one input
symbol by construction.

Outputs, written to --outdir:
  automata_gen.hpp        NUM_GROUPS, NUM_REPORTS and NUM_MASK_PACKETS
  automata_gen_body.hpp   the groups, their report path and automata_stage()
  reportmap.txt           "<report id> <ste id> <report code>"
  merged.anml             the automaton as compiled, for checking against VASim
  stats.txt               sizes of what was generated

A group is one dataflow process holding a set of connected components.

Reports follow the Ultrascan report aggregator (RAGG): a group's report
vector is cut into slices of up to 64 bits, and a slice is latched into its
FIFO on the symbols where any of its enabled reports fires. A serializer
outside the symbol loop turns each set bit into a {position, report id}
record, and a tree of arbiters merges the records at one record per clock.
A report mask read from the head of the input silences chosen report states
without a rebuild.

Two places where this differs from VASim, which treats a newline as the end
of one data stream and the start of the next:
  - start-of-data states are enabled for the first symbol of the input only;
    VASim also enables them for the symbol after every newline.
  - high-only-on-eod is ignored (a warning is printed): such a state reports
    whenever it matches; in VASim only on a newline or the last symbol.
"""

import argparse
import os
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict

MERGE_FANIN = 8
SLICE_BITS = 64            # report bits per aggregator, as in the Ultrascan RAGG
MASK_BITS_PER_PACKET = 256   # one 32-byte input packet


# ---------------------------------------------------------------- symbol sets

_ESCAPES = {
    'n': {0x0a}, 'r': {0x0d}, 't': {0x09}, 'f': {0x0c}, 'v': {0x0b},
    'a': {0x07}, 'b': {0x08}, 'e': {0x1b}, '0': {0x00},
    'd': set(range(0x30, 0x3a)),
    's': {0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x20},
    'w': set(range(0x30, 0x3a)) | set(range(0x41, 0x5b)) | set(range(0x61, 0x7b)) | {0x5f},
}
_ALL = set(range(256))


def _atom(s, i):
    """Parse one atom of a symbol set at s[i]. Returns (set of bytes, next index)."""
    ch = s[i]
    if ch != '\\':
        return {ord(ch)}, i + 1
    if i + 1 >= len(s):
        raise ValueError('dangling backslash')
    e = s[i + 1]
    if e == 'x':
        return {int(s[i + 2:i + 4], 16)}, i + 4
    if e in _ESCAPES:
        return set(_ESCAPES[e]), i + 2
    if e in 'DSW':
        return _ALL - _ESCAPES[e.lower()], i + 2
    return {ord(e)}, i + 2


def parse_symbol_set(s):
    """ANML symbol-set string -> frozenset of byte values."""
    if s == '*' or s == '.':
        return frozenset(_ALL)
    if not (s.startswith('[') and s.endswith(']')):
        out, i = _atom(s, 0)
        if i != len(s):
            raise ValueError('unsupported symbol-set %r' % s)
        return frozenset(out)
    body = s[1:-1]
    negate = body.startswith('^')
    if negate:
        body = body[1:]
    out = set()
    i = 0
    while i < len(body):
        lo, i = _atom(body, i)
        if i < len(body) - 1 and body[i] == '-' and len(lo) == 1:
            hi, i = _atom(body, i + 1)
            if len(hi) != 1:
                raise ValueError('bad range in %r' % s)
            a, b = min(lo), min(hi)
            if b < a:
                raise ValueError('reversed range in %r' % s)
            out |= set(range(a, b + 1))
        else:
            out |= lo
    return frozenset(_ALL - out if negate else out)


def ranges_of(symset):
    """Sorted list of inclusive (lo, hi) ranges covering symset."""
    out = []
    for v in sorted(symset):
        if out and out[-1][1] == v - 1:
            out[-1][1] = v
        else:
            out.append([v, v])
    return [(a, b) for a, b in out]


def symset_to_anml(symset):
    return '[' + ''.join(
        '\\x%02x' % a if a == b else '\\x%02x-\\x%02x' % (a, b)
        for a, b in ranges_of(symset)) + ']'


def symset_to_cpp(symset, var='c'):
    rs = ranges_of(symset)
    if not rs:
        return 'false'
    terms = []
    for a, b in rs:
        if a == 0 and b == 255:
            return 'true'
        if a == b:
            terms.append('(%s == 0x%02x)' % (var, a))
        elif a == 0:
            terms.append('(%s <= 0x%02x)' % (var, b))
        elif b == 255:
            terms.append('(%s >= 0x%02x)' % (var, a))
        else:
            terms.append('(%s >= 0x%02x && %s <= 0x%02x)' % (var, a, var, b))
    return ' || '.join(terms)


# ---------------------------------------------------------------------- model

class Ste:
    __slots__ = ('id', 'symset', 'start', 'succ', 'pred', 'report', 'code')

    def __init__(self, id_, symset, start):
        self.id = id_
        self.symset = symset
        self.start = start      # 'none', 'all-input' or 'start-of-data'
        self.succ = []
        self.pred = []
        self.report = False
        self.code = ''


def _local(tag):
    return tag.rsplit('}', 1)[-1]


def load_anml(paths):
    """Read ANML files into ({id: Ste}, ids of high-only-on-eod states).

    Ids are prefixed when files collide.
    """
    stes = {}
    eod = []
    parsed = []
    seen = set()
    collide = False
    for p in paths:
        root = ET.parse(p).getroot()
        elems = []
        for el in root.iter():
            tag = _local(el.tag)
            if tag == 'state-transition-element':
                elems.append(el)
            elif tag in ('or', 'and', 'inverter', 'counter', 'nor', 'nand',
                         'sum-of-products', 'product-of-sums'):
                sys.exit('%s: <%s> elements are not supported (STEs only)' % (p, tag))
        ids = {el.get('id') for el in elems}
        if ids & seen:
            collide = True
        seen |= ids
        parsed.append((p, elems))

    for n, (p, elems) in enumerate(parsed):
        prefix = 'f%d_' % n if collide else ''
        edges = []
        for el in elems:
            sid = prefix + el.get('id')
            try:
                symset = parse_symbol_set(el.get('symbol-set'))
            except (ValueError, IndexError) as e:
                sys.exit('%s: STE %s: %s' % (p, el.get('id'), e))
            start = el.get('start', 'none')
            if start not in ('none', 'all-input', 'start-of-data'):
                sys.exit('%s: STE %s: unknown start type %r' % (p, el.get('id'), start))
            s = Ste(sid, symset, start)
            if el.get('high-only-on-eod') is not None:
                eod.append(sid)
            for ch in el:
                tag = _local(ch.tag)
                if tag == 'activate-on-match':
                    edges.append((sid, prefix + ch.get('element').split(':')[0]))
                elif tag == 'report-on-match':
                    s.report = True
                    s.code = ch.get('reportcode', '') or ''
            stes[sid] = s
        for a, b in edges:
            if b not in stes:
                sys.exit('%s: STE %s activates unknown element %s' % (p, a, b))
        for a, b in sorted(set(edges)):
            stes[a].succ.append(b)
            stes[b].pred.append(a)
    return stes, eod


def components(stes):
    parent = {i: i for i in stes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for s in stes.values():
        for t in s.succ:
            a, b = find(s.id), find(t)
            if a != b:
                parent[a] = b
    comps = defaultdict(list)
    for i in stes:
        comps[find(i)].append(i)
    return list(comps.values())


def mask_packets(num_reports):
    """Input packets holding the report mask: an even number, so whole 64-byte bursts."""
    n = max(1, -(-num_reports // MASK_BITS_PER_PACKET))
    return n + (n & 1)


def pack_groups(comps, stes, max_states, max_reports):
    """First-fit decreasing: components into groups bounded in states and reports."""
    groups = []
    for comp in sorted(comps, key=lambda c: (-len(c), c[0])):
        nrep = sum(1 for i in comp if stes[i].report)
        for g in groups:
            if g[0] + len(comp) <= max_states and g[1] + nrep <= max_reports:
                g[0] += len(comp)
                g[1] += nrep
                g[2].extend(comp)
                break
        else:
            groups.append([len(comp), nrep, list(comp)])
    return [g[2] for g in groups]


# -------------------------------------------------------------------- codegen

def or_expr(terms):
    if not terms:
        return 'false'
    return ' | '.join(terms)


def gen_group(gi, ids, stes, base_id, npackets, out, reportmap):
    """Emit group <gi>: step, symbol loop and, if it reports, its serializer.

    Returns (number of reports, stored enable bits, character classes, slices).
    """
    members = [stes[i] for i in ids]

    # Stored enable bits: every state that is not always enabled
    stored = [s for s in members if s.start != 'all-input']
    en_index = {s.id: n for n, s in enumerate(stored)}
    nbits = len(stored)

    # Shared character classes
    class_of = {}
    classes = []
    for s in members:
        if s.symset not in class_of:
            class_of[s.symset] = len(classes)
            classes.append(s.symset)

    act = {s.id: 'a%d' % n for n, s in enumerate(members)}
    reports = [s for s in members if s.report]
    nrep = len(reports)
    # Inclusive bit ranges of the report vector, one aggregator each
    slices = [(lo, min(lo + SLICE_BITS, nrep) - 1) for lo in range(0, nrep, SLICE_BITS)]

    init = 0
    for s in stored:
        if s.start == 'start-of-data':
            init |= 1 << en_index[s.id]

    w = out.append
    w('// ---- group %d: %d states, %d stored enables, %d classes, %d reports (ids %d..%d)'
      % (gi, len(members), nbits, len(classes), nrep, base_id, base_id + nrep - 1))
    if nbits:
        w('typedef ap_uint<%d> en_%d_t;' % (nbits, gi))
    if nrep:
        w('typedef ap_uint<%d> rep_%d_t;' % (nrep, gi))
        for j, (lo, hi) in enumerate(slices):
            w('typedef ap_uint<%d> slice_%d_%d_t;' % (hi - lo + 1, gi, j))
            w('struct raw_%d_%d_t' % (gi, j))
            w('{')
            w('    UINT pos;')
            w('    slice_%d_%d_t bits;' % (gi, j))
            w('    BOOL done;')
            w('};')
    w('')
    params = ['UBYTE c']
    if nbits:
        params.append('en_%d_t &en' % gi)
    if nrep:
        params.append('rep_%d_t &rep' % gi)
    w('static void step_group_%d(%s)' % (gi, ', '.join(params)))
    w('{')
    w('#pragma HLS INLINE')
    w('    // Character classes: these do not depend on the automaton state')
    for n, cs in enumerate(classes):
        w('    const bool m%d = %s;' % (n, symset_to_cpp(cs)))
    w('    // Activations: enabled and matching')
    for s in members:
        m = 'm%d' % class_of[s.symset]
        if s.start == 'all-input':
            w('    const bool %s = %s;' % (act[s.id], m))
        else:
            w('    const bool %s = en[%d] && %s;' % (act[s.id], en_index[s.id], m))
    if nbits:
        w('    // Next enables: any predecessor active')
        w('    en_%d_t nx = 0;' % gi)
        for s in stored:
            if s.pred:
                w('    nx[%d] = %s;' % (en_index[s.id], or_expr([act[p] for p in s.pred])))
        w('    en = nx;')
    if nrep:
        w('    // Reports')
        w('    rep_%d_t r = 0;' % gi)
        for bit, s in enumerate(reports):
            w('    r[%d] = %s;' % (bit, act[s.id]))
            reportmap.append('%d %s %s' % (base_id + bit, s.id, s.code))
        w('    rep = r;')
    w('}')
    w('')

    # ---- symbol loop
    params = ['hls::stream<InputPacket> &inStream']
    for j in range(len(slices)):
        params.append('hls::stream<raw_%d_%d_t> &raw%d' % (gi, j, j))
    w('static void compute_group_%d(%s)' % (gi, ', '.join(params)))
    w('{')
    w('#pragma HLS INLINE OFF')
    if nbits:
        w('    en_%d_t en = en_%d_t("%x", 16);' % (gi, gi, init))
    if nrep:
        w('    rep_%d_t mask = 0;' % gi)
    w('    BOOL ended = false;')
    w('')
    w('    // The input starts with the report mask, one bit per report id')
    w('    for (int p = 0; p < NUM_MASK_PACKETS; p++)')
    w('    {')
    w('        InputPacket hp;')
    w('        inStream.read(hp);')
    w('        if (hp.done)')
    w('        {')
    w('            ended = true;')
    w('            break;')
    w('        }')
    if nrep:
        w('        ap_uint<%d> bits;' % MASK_BITS_PER_PACKET)
        w('        for (int i = 0; i < INPUT_PACKETSIZE; i++)')
        w('        {')
        w('#pragma HLS UNROLL')
        w('            bits(8 * i + 7, 8 * i) = hp.symbols[i];')
        w('        }')
        for p in range(npackets):
            lo = max(base_id, p * MASK_BITS_PER_PACKET)
            hi = min(base_id + nrep, (p + 1) * MASK_BITS_PER_PACKET) - 1
            if lo <= hi:
                w('        if (p == %d)' % p)
                w('        {')
                w('            mask(%d, %d) = bits(%d, %d);'
                  % (hi - base_id, lo - base_id,
                     hi - p * MASK_BITS_PER_PACKET, lo - p * MASK_BITS_PER_PACKET))
                w('        }')
    w('    }')
    w('')
    w('    UINT counter = 0;')
    w('    InputPacket current = {};')
    w('    ap_uint<5> symbol_i = 0; // INPUT_PACKETSIZE is 32, so this wraps by itself')
    w('')
    w('    while (!ended)')
    w('    {')
    w('#pragma HLS pipeline II = 1')
    w('        if (symbol_i == 0)')
    w('        {')
    w('            inStream.read(current);')
    w('            if (current.done)')
    w('            {')
    w('                break;')
    w('            }')
    w('        }')
    w('')
    w('        UBYTE symbol = current.symbols[symbol_i];')
    args = ['symbol']
    if nbits:
        args.append('en')
    if nrep:
        w('        rep_%d_t rep;' % gi)
        args.append('rep')
    w('        step_group_%d(%s);' % (gi, ', '.join(args)))
    if nrep:
        w('        rep &= mask;')
        for j, (lo, hi) in enumerate(slices):
            w('        slice_%d_%d_t s%d = rep(%d, %d);' % (gi, j, j, hi, lo))
            w('        if (s%d != 0)' % j)
            w('        {')
            w('            raw_%d_%d_t e;' % (gi, j))
            w('            e.pos = counter;')
            w('            e.bits = s%d;' % j)
            w('            e.done = false;')
            w('            raw%d.write(e);' % j)
            w('        }')
    w('')
    w('        counter += 1;')
    w('        symbol_i += 1;')
    w('    }')
    for j in range(len(slices)):
        w('')
        w('    raw_%d_%d_t last%d;' % (gi, j, j))
        w('    last%d.pos = 0;' % j)
        w('    last%d.bits = 0;' % j)
        w('    last%d.done = true;' % j)
        w('    raw%d.write(last%d);' % (j, j))
    w('}')
    w('')

    # ---- serializer: one record per set bit, lowest report id first
    for j, (lo, hi) in enumerate(slices):
        width = hi - lo + 1
        idxw = max(1, (width - 1).bit_length())
        w('static void serialize_%d_%d(hls::stream<raw_%d_%d_t> &rawStream, hls::stream<Match> &outStream)'
          % (gi, j, gi, j))
        w('{')
        w('#pragma HLS INLINE OFF')
        w('    while (1)')
        w('    {')
        w('        raw_%d_%d_t e;' % (gi, j))
        w('        rawStream.read(e);')
        w('        if (e.done)')
        w('        {')
        w('            break;')
        w('        }')
        w('        slice_%d_%d_t bits = e.bits;' % (gi, j))
        w('        while (bits != 0)')
        w('        {')
        w('#pragma HLS pipeline II = 1')
        w('            slice_%d_%d_t low = bits & slice_%d_%d_t(~bits + 1); // lowest set bit' % (gi, j, gi, j))
        w('            ap_uint<%d> idx = 0;' % idxw)
        w('            for (int i = 0; i < %d; i++)' % width)
        w('            {')
        w('#pragma HLS UNROLL')
        w('                if (low[i])')
        w('                {')
        w('                    idx |= ap_uint<%d>(i);' % idxw)
        w('                }')
        w('            }')
        w('            Match match;')
        w('            match.pos = e.pos;')
        w('            match.id = %d + idx;' % (base_id + lo))
        w('            match.reserved = 0;')
        w('            match.valid = 1;')
        w('            outStream.write(match);')
        w('            bits = bits & slice_%d_%d_t(bits - 1); // clear it' % (gi, j))
        w('        }')
        w('    }')
        w('')
        w('    Match donematch = {0, 0, 0, 0};')
        w('    outStream.write(donematch);')
        w('}')
        w('')
    return nrep, nbits, len(classes), len(slices)


def gen_merge(k, out):
    """Arbiter over k record streams: grants one non-empty input per clock."""
    w = out.append
    ins = ', '.join('hls::stream<Match> &in%d' % i for i in range(k))
    w('static void merge%d(%s, hls::stream<Match> &outStream)' % (k, ins))
    w('{')
    w('#pragma HLS INLINE OFF')
    w('    ap_uint<%d> ndone = 0;' % (k.bit_length()))
    w('    while (ndone < %d)' % k)
    w('    {')
    w('#pragma HLS pipeline II = 1')
    w('        Match m;')
    w('        BOOL got = true;')
    for i in range(k):
        w('        %sif (!in%d.empty())' % ('' if i == 0 else 'else ', i))
        w('        {')
        w('            in%d.read(m);' % i)
        w('        }')
    w('        else')
    w('        {')
    w('            got = false;')
    w('        }')
    w('        if (got)')
    w('        {')
    w('            if (m.valid)')
    w('            {')
    w('                outStream.write(m);')
    w('            }')
    w('            else')
    w('            {')
    w('                ndone += 1; // that input has sent everything')
    w('            }')
    w('        }')
    w('    }')
    w('')
    w('    Match donematch = {0, 0, 0, 0};')
    w('    outStream.write(donematch);')
    w('}')
    w('')


def gen_stage(group_slices, out):
    """Emit automata_stage(): groups, serializers and the arbiter tree."""
    reporting = [(gi, j) for gi, n in enumerate(group_slices) for j in range(n)]

    # Plan the tree first, so the arbiters it needs are emitted before it
    decls = []
    calls = []
    level = ['rec_%d_%d' % r for r in reporting]
    arities = set()
    depth = 0
    while len(level) > 1:
        nxt = []
        for n in range(0, len(level), MERGE_FANIN):
            chunk = level[n:n + MERGE_FANIN]
            if len(chunk) == 1:
                nxt.append(chunk[0])
                continue
            last = len(level) <= MERGE_FANIN
            name = 'matchStream' if last else 't%d_%d' % (depth, len(nxt))
            if not last:
                decls.append('    hls::stream<Match, 16> %s;' % name)
            arities.add(len(chunk))
            calls.append('    merge%d(%s, %s);' % (len(chunk), ', '.join(chunk), name))
            nxt.append(name)
        level = nxt
        depth += 1
    for k in sorted(arities):
        gen_merge(k, out)

    single = len(reporting) == 1
    w = out.append
    w('static void automata_stage(hls::stream<InputPacket> inStreamArray[NUM_GROUPS], hls::stream<Match> &matchStream)')
    w('{')
    w('#pragma HLS INLINE OFF')
    for r in reporting:
        w('    hls::stream<raw_%d_%d_t, 32> raw_%d_%d;' % (r + r))
        if not single:
            w('    hls::stream<Match, 16> rec_%d_%d;' % r)
    out.extend(decls)
    w('')
    w('#pragma HLS dataflow')
    for gi, n in enumerate(group_slices):
        raws = ''.join(', raw_%d_%d' % (gi, j) for j in range(n))
        w('    compute_group_%d(inStreamArray[%d]%s);' % (gi, gi, raws))
        for j in range(n):
            w('    serialize_%d_%d(raw_%d_%d, %s);'
              % (gi, j, gi, j, 'matchStream' if single else 'rec_%d_%d' % (gi, j)))
    out.extend(calls)
    w('}')
    return depth


def write_merged_anml(path, stes, order):
    with open(path, 'w') as f:
        f.write('<anml version="1.0" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n')
        f.write('<automata-network id="anml2hls">\n')
        for i in order:
            s = stes[i]
            f.write('<state-transition-element id="%s" symbol-set="%s" start="%s">\n'
                    % (s.id, symset_to_anml(s.symset), s.start))
            for t in s.succ:
                f.write('\t<activate-on-match element="%s"/>\n' % t)
            if s.report:
                f.write('\t<report-on-match reportcode="%s"/>\n' % s.code)
            f.write('</state-transition-element>\n')
        f.write('</automata-network>\n</anml>\n')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('anml', nargs='+', help='ANML file(s); several are compiled into one kernel')
    ap.add_argument('--outdir', required=True)
    ap.add_argument('--group-states', type=int, default=512,
                    help='pack connected components into groups of at most this many states')
    ap.add_argument('--group-reports', type=int, default=128,
                    help='and at most this many report states')
    args = ap.parse_args()

    stes, eod = load_anml(args.anml)
    eod = [i for i in eod if stes[i].report]
    if eod:
        print('warning: high-only-on-eod is ignored for %d report state(s): %s%s'
              % (len(eod), ' '.join(eod[:8]), ' ...' if len(eod) > 8 else ''), file=sys.stderr)
    if not stes:
        sys.exit('no STEs found')
    num_reports = sum(1 for s in stes.values() if s.report)
    if num_reports == 0:
        sys.exit('the automaton has no report states')
    if num_reports > 65536:
        sys.exit('%d report states, but a match record addresses at most 65536' % num_reports)
    comps = components(stes)
    groups = pack_groups(comps, stes, args.group_states, args.group_reports)
    npackets = mask_packets(num_reports)

    os.makedirs(args.outdir, exist_ok=True)
    out = []
    reportmap = []
    group_reports = []
    group_slices = []
    stats = []
    base = 0
    for gi, ids in enumerate(groups):
        nrep, nbits, ncls, nslices = gen_group(gi, ids, stes, base, npackets, out, reportmap)
        group_reports.append(nrep)
        group_slices.append(nslices)
        stats.append('group %d: states=%d stored_enables=%d classes=%d reports=%d'
                     % (gi, len(ids), nbits, ncls, nrep))
        base += nrep
    tree_depth = gen_stage(group_slices, out)

    src = ' '.join(os.path.basename(p) for p in args.anml[:4]) + (' ...' if len(args.anml) > 4 else '')
    hdr = ['// Generated by anml2hls.py from: %s' % src,
           '// Do not edit.',
           '#ifndef _AUTOMATA_GEN_HPP_',
           '#define _AUTOMATA_GEN_HPP_',
           '',
           '#define NUM_GROUPS (%d)' % len(groups),
           '#define NUM_REPORTS (%d)' % num_reports,
           '#define NUM_MASK_PACKETS (%d)' % npackets,
           '',
           '#endif']
    body = ['// Generated by anml2hls.py from: %s' % src,
            '// Do not edit. Included once, by krnl_automata.cpp.',
            ''] + out

    with open(os.path.join(args.outdir, 'automata_gen.hpp'), 'w') as f:
        f.write('\n'.join(hdr) + '\n')
    with open(os.path.join(args.outdir, 'automata_gen_body.hpp'), 'w') as f:
        f.write('\n'.join(body) + '\n')
    with open(os.path.join(args.outdir, 'reportmap.txt'), 'w') as f:
        f.write('\n'.join(reportmap) + '\n')
    write_merged_anml(os.path.join(args.outdir, 'merged.anml'), stes,
                      [i for ids in groups for i in ids])

    nedges = sum(len(s.succ) for s in stes.values())
    maxfan = max(len(s.pred) for s in stes.values())
    summary = ['states=%d edges=%d reports=%d components=%d max_fan_in=%d groups=%d '
               'aggregators=%d merge_levels=%d mask_packets=%d'
               % (len(stes), nedges, num_reports, len(comps), maxfan, len(groups),
                  sum(group_slices), tree_depth, npackets)] + stats
    with open(os.path.join(args.outdir, 'stats.txt'), 'w') as f:
        f.write('\n'.join(summary) + '\n')
    print(summary[0])


if __name__ == '__main__':
    main()
