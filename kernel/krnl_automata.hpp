// Compiled-automaton kernel: the kernel interface. Record layouts are in records.hpp.
//
// Derived from the ReLev kernel (MIT License, Copyright (c) 2025 Tommy Tracy II,
// University of Virginia). The Levenshtein overlay and its configuration
// packets are replaced by automata generated from ANML by gen/anml2hls.py.

#ifndef _KRNL_AUTOMATA_H_
#define _KRNL_AUTOMATA_H_

#include <ap_int.h>
#include <hls_stream.h>
#include <stdint.h>

#include "records.hpp"

// NUM_GROUPS, NUM_REPORTS and NUM_MASK_PACKETS for the automaton being built
#include "automata_gen.hpp"

extern "C"
{
    // The input is NUM_MASK_PACKETS packets of report mask (bit i enables
    // report id i, least significant bit of the first byte first), then the
    // symbols. num_input_bytes counts both and must be a multiple of
    // IO_READ_BURST.
    // output must hold max_out_packs MatchPacks, at least 1.
    void krnl_automata(InputPack *input, MatchPack *output, int num_input_bytes, int max_out_packs);
}

#endif
