// FPGA host for the compiled-automaton kernel (XRT native API).
//
//   host.exe <xclbin> <input file> <reportmap.txt> <reports out> [silence list] [max records]
//
// Writes reports in VASim's format ("offset : id : code") to <reports out>.
// The silence list names report states (STE ids, one per line) to mask off
// for this run; pass "" for none.

#include <chrono>
#include <cstring>
#include <fstream>
#include <iostream>
#include <vector>

#include "experimental/xrt_bo.h"
#include "experimental/xrt_device.h"
#include "experimental/xrt_kernel.h"

#include "decode.hpp"

int main(int argc, char **argv)
{
    if (argc < 5)
    {
        std::cerr << "Usage: " << argv[0] << " <xclbin> <input file> <reportmap.txt> <reports out> [silence list] [max records]" << std::endl;
        return EXIT_FAILURE;
    }

    auto map = read_reportmap(argv[3]);
    auto silenced = read_silenced(argc > 5 ? argv[5] : "", map);
    size_t fsize = 0;
    auto data = build_input(argv[2], map.size(), silenced, fsize);
    if (data.size() > (size_t)INT32_MAX)
    {
        std::cerr << "Error: input is too large for one kernel invocation" << std::endl;
        return EXIT_FAILURE;
    }

    // Output capacity in records. The kernel never writes past it and says
    // how many records it produced, so a small buffer is detected, not silent.
    size_t max_records = argc > 6 ? std::stoul(argv[6]) : std::max<size_t>(data.size(), 1 << 16);
    size_t max_out_packs = max_records / OUTPUT_PACKETSIZE + 1;
    size_t out_bytes = max_out_packs * sizeof(MatchPack);

    std::cout << "Input: " << fsize << " bytes, " << data.size() << " with the report mask and padding; "
              << silenced.size() << " of " << map.size() << " report states silenced" << std::endl;

    int device_index = 0;
    auto device = xrt::device(device_index);
    std::cout << "Loading " << argv[1] << std::endl;
    auto uuid = device.load_xclbin(argv[1]);
    xrt::kernel krnl = xrt::kernel(device, uuid, "krnl_automata");

    xrt::bo bo_in = xrt::bo(device, data.size(), krnl.group_id(0));
    bo_in.write(data.data());

    // Zero the output on the device, so that records left in device memory
    // by an earlier run can never be read as results of this one.
    xrt::bo bo_out = xrt::bo(device, out_bytes, krnl.group_id(1));
    {
        std::vector<char> zeroes(out_bytes, 0);
        bo_out.write(zeroes.data());
    }
    bo_out.sync(XCL_BO_SYNC_BO_TO_DEVICE);
    MatchPack *bo_out_map = bo_out.map<MatchPack *>();

    auto t0 = std::chrono::high_resolution_clock::now();
    bo_in.sync(XCL_BO_SYNC_BO_TO_DEVICE);
    auto t1 = std::chrono::high_resolution_clock::now();
    auto run = krnl(bo_in, bo_out, (int)data.size(), (int)max_out_packs);
    run.wait();
    auto t2 = std::chrono::high_resolution_clock::now();
    bo_out.sync(XCL_BO_SYNC_BO_FROM_DEVICE);
    auto t3 = std::chrono::high_resolution_clock::now();

    std::ofstream f(argv[4]);
    DecodeResult res = decode_matches(bo_out_map, max_out_packs, fsize, map, f);
    f.close();

    double kernel_ms = std::chrono::duration<double, std::milli>(t2 - t1).count();
    double total_ms = std::chrono::duration<double, std::milli>(t3 - t0).count();
    std::cout << "symbols=" << fsize << " silenced=" << silenced.size() << " records=" << res.produced << " stored=" << res.stored
              << " in_padding=" << res.in_padding << " reports=" << res.reports << std::endl;
    std::cout << "Kernel time: " << kernel_ms << " ms, " << (data.size() / 1e6) / (kernel_ms / 1e3) << " MB/s" << std::endl;
    std::cout << "With transfers: " << total_ms << " ms, " << (data.size() / 1e6) / (total_ms / 1e3) << " MB/s" << std::endl;

    return check_decode(res) ? 0 : EXIT_FAILURE;
}
