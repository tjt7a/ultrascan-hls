// Software run of the kernel: the same C++ that is synthesized, compiled with
// g++ against the HLS headers. Writes reports in VASim's format.
//
//   sim <input file> <reportmap.txt> <reports out> [silence list] [max_out_packs]
//
// The silence list names report states (STE ids, one per line) to mask off;
// pass "" for none.

#include <fstream>
#include <iostream>
#include <vector>

#include "decode.hpp"
#include "krnl_automata.hpp"

int main(int argc, char **argv)
{
    if (argc < 4)
    {
        std::cerr << "Usage: " << argv[0] << " <input file> <reportmap.txt> <reports out> [silence list] [max_out_packs]" << std::endl;
        return EXIT_FAILURE;
    }

    auto map = read_reportmap(argv[2]);
    if (map.size() != NUM_REPORTS || mask_bytes(map.size()) != (size_t)NUM_MASK_PACKETS * INPUT_PACKETSIZE)
    {
        std::cerr << "Error: the report map does not belong to this kernel" << std::endl;
        return EXIT_FAILURE;
    }
    auto silenced = read_silenced(argc > 4 ? argv[4] : "", map);

    size_t fsize = 0;
    auto data = build_input(argv[1], map.size(), silenced, fsize);

    // Room for four records per input byte unless told otherwise; a shortfall
    // is detected by check_decode, not silent
    size_t max_out_packs = argc > 5 ? std::stoul(argv[5]) : data.size() / 2 + 1;
    std::vector<MatchPack> out(max_out_packs);

    krnl_automata((InputPack *)data.data(), out.data(), (int)data.size(), (int)max_out_packs);

    std::ofstream f(argv[3]);
    DecodeResult res = decode_matches(out.data(), out.size(), fsize, map, f);
    std::cout << "symbols=" << fsize << " silenced=" << silenced.size() << " records=" << res.produced
              << " stored=" << res.stored << " in_padding=" << res.in_padding << " reports=" << res.reports << std::endl;
    return check_decode(res) ? 0 : EXIT_FAILURE;
}
