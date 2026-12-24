#!/bin/bash
# compare.sh <input file> <reports file> <silence list or ""> <anml file>...
#
# Runs VASim on the original ANML file(s) and the same input, and compares the
# (offset, state) pairs of its reports with the given reports file. Using the
# originals, not the generator's merged.anml, also checks the generator's ANML
# parser. States named in the silence list are dropped from VASim's reports.
#
# If the generator had to prefix state ids because the files share ids, the
# two sides will not match: pass build/<NAME>/gen/merged.anml instead.
set -e
VASIM=${VASIM:-/home/tjt7a/src/VASim/vasim}
input=$(realpath "$1"); ours=$(realpath "$2")
silence=/dev/null
if [ -n "$3" ]; then silence=$(realpath "$3"); fi
shift 3
if [ $# -eq 0 ]; then echo "compare.sh: no ANML files given" >&2; exit 2; fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
: > "$tmp/vasim_reports"
for anml in "$@"; do
    anml=$(realpath "$anml")
    rm -f "$tmp/reports_0tid_0packet.txt"
    (cd "$tmp" && "$VASIM" -r "$anml" "$input" > vasim.log 2>&1) || { cat "$tmp/vasim.log"; exit 2; }
    if [ -f "$tmp/reports_0tid_0packet.txt" ]; then cat "$tmp/reports_0tid_0packet.txt" >> "$tmp/vasim_reports"; fi
done
norm() { awk -F' : ' 'FILENAME==ARGV[1] {off[$1]=1; next} !($2 in off) {print $1 " " $2}' "$silence" "$1" | sort -k1,1n -k2,2 -u; }
norm "$tmp/vasim_reports" > "$tmp/a"
norm "$ours" > "$tmp/b"
all=$(sort -u "$tmp/vasim_reports" | wc -l)
na=$(wc -l < "$tmp/a"); nb=$(wc -l < "$tmp/b")
if cmp -s "$tmp/a" "$tmp/b"; then
    echo "PASS: $nb reports, identical to VASim ($all before silencing)"
else
    echo "FAIL: VASim has $na reports, this run has $nb"
    diff "$tmp/a" "$tmp/b" | head -20
    exit 1
fi
