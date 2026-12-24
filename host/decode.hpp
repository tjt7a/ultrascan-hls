// Shared by the FPGA host and the software test: building the input and turning
// match records back into VASim-style report lines.

#ifndef _DECODE_HPP_
#define _DECODE_HPP_

#include <cstdint>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <tuple>
#include <vector>

#include "records.hpp"

struct ReportState
{
    std::string id;
    std::string code;
};

// reportmap.txt: "<report id> <ste id> <report code>", ids 0..n-1
inline std::vector<ReportState> read_reportmap(const std::string &fn)
{
    std::vector<ReportState> map;
    std::ifstream f(fn);
    if (!f)
    {
        std::cerr << "Error: cannot open report map " << fn << std::endl;
        exit(EXIT_FAILURE);
    }
    std::string line;
    while (std::getline(f, line))
    {
        std::istringstream ss(line);
        size_t id;
        ReportState r;
        if (!(ss >> id >> r.id))
            continue;
        ss >> r.code;
        if (id >= map.size())
            map.resize(id + 1);
        map[id] = r;
    }
    return map;
}

// Size of the report mask at the head of the input: whole 64-byte bursts, at least one.
// Must agree with mask_packets() in gen/anml2hls.py.
inline size_t mask_bytes(size_t num_reports)
{
    size_t packets = (num_reports + 8 * INPUT_PACKETSIZE - 1) / (8 * INPUT_PACKETSIZE);
    if (packets == 0)
        packets = 1;
    packets += packets & 1;
    return packets * INPUT_PACKETSIZE;
}

// The ids of the report states named in a file, one STE id per line.
// An empty file name silences nothing.
inline std::set<size_t> read_silenced(const std::string &fn, const std::vector<ReportState> &map)
{
    std::set<size_t> silenced;
    if (fn.empty())
        return silenced;
    std::ifstream f(fn);
    if (!f)
    {
        std::cerr << "Error: cannot open silence list " << fn << std::endl;
        exit(EXIT_FAILURE);
    }
    std::map<std::string, size_t> by_name;
    for (size_t i = 0; i < map.size(); i++)
        by_name[map[i].id] = i;
    std::string name;
    while (f >> name)
    {
        auto it = by_name.find(name);
        if (it == by_name.end())
        {
            std::cerr << "Error: " << name << " in " << fn << " is not a report state of this automaton" << std::endl;
            exit(EXIT_FAILURE);
        }
        silenced.insert(it->second);
    }
    return silenced;
}

// Kernel input: the report mask, then the file, zero-padded to a multiple of
// IO_READ_BURST. fsize is the size of the file alone.
inline std::vector<unsigned char> build_input(const std::string &fn, size_t num_reports,
                                              const std::set<size_t> &silenced, size_t &fsize)
{
    std::ifstream f(fn, std::ios::binary);
    if (!f)
    {
        std::cerr << "Error: cannot open input " << fn << std::endl;
        exit(EXIT_FAILURE);
    }
    std::vector<unsigned char> data((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    fsize = data.size();

    size_t head = mask_bytes(num_reports);
    std::vector<unsigned char> buf(head, 0);
    for (size_t id = 0; id < num_reports; id++)
    {
        if (!silenced.count(id))
            buf[id / 8] |= 1 << (id % 8);
    }
    buf.insert(buf.end(), data.begin(), data.end());
    buf.resize(((buf.size() + IO_READ_BURST - 1) / IO_READ_BURST) * IO_READ_BURST, 0);
    return buf;
}

struct DecodeResult
{
    bool terminated = false;  // a terminating record was found
    uint64_t stored = 0;      // records read back
    uint64_t produced = 0;    // records the automata produced
    uint64_t in_padding = 0;  // records for symbols of the zero padding
    uint64_t unmapped = 0;    // records whose id is not in the report map
    uint64_t reports = 0;     // report lines written
};

// Write "offset : id : code" lines, ordered by offset then id, to out
inline DecodeResult decode_matches(const MatchPack *packs, size_t num_packs, size_t fsize,
                                   const std::vector<ReportState> &map, std::ostream &out)
{
    DecodeResult res;
    std::set<std::tuple<uint32_t, std::string, std::string>> lines;

    for (size_t j = 0; j < num_packs && !res.terminated; j++)
    {
        for (int k = 0; k < OUTPUT_PACKETSIZE; k++)
        {
            const Match &m = packs[j].matches[k];
            if (!m.valid)
            {
                res.terminated = true;
                res.produced = m.pos;
                break;
            }
            res.stored++;
            if (m.pos >= fsize)
            {
                res.in_padding++;
                continue;
            }
            if (m.id >= map.size())
            {
                res.unmapped++;
                continue;
            }
            lines.insert(std::make_tuple(m.pos, map[m.id].id, map[m.id].code));
        }
    }

    for (const auto &l : lines)
    {
        out << std::get<0>(l) << " : " << std::get<1>(l) << " : " << std::get<2>(l) << "\n";
    }
    res.reports = lines.size();
    return res;
}

// Returns false if the results cannot be trusted
inline bool check_decode(const DecodeResult &res)
{
    bool ok = true;
    if (!res.terminated)
    {
        std::cerr << "Error: the output has no terminating record; the results are incomplete" << std::endl;
        ok = false;
    }
    else if (res.produced != res.stored)
    {
        std::cerr << "Error: the automata produced " << res.produced << " records but the output buffer held "
                  << res.stored << "; rerun with a larger output buffer" << std::endl;
        ok = false;
    }
    if (res.unmapped != 0)
    {
        std::cerr << "Error: " << res.unmapped << " records have an id that is not in the report map; "
                  << "the report map does not belong to this kernel" << std::endl;
        ok = false;
    }
    return ok;
}

#endif
