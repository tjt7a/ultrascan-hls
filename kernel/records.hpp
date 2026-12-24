// Record layouts shared by the kernel and the host. Plain C++: nothing here
// depends on the automaton being built or on the HLS headers.
//
// Derived from the ReLev kernel (MIT License, Copyright (c) 2025 Tommy Tracy II,
// University of Virginia).

#ifndef _RECORDS_HPP_
#define _RECORDS_HPP_

#include <stdint.h>

#define IO_READ_BURST (64) // 64 bytes = 512 bits, max width of HBM
#define INPUT_PACKETSIZE (32)
#define OUTPUT_PACKETSIZE (8)

typedef uint16_t USHORT;
typedef uint8_t UBYTE;
typedef uint32_t UINT;
typedef bool BOOL;

// The input is read in <IO_READ_BURST> chunks of symbols
struct InputPack
{
    UBYTE symbols[IO_READ_BURST];
};

struct InputPacket
{
    UBYTE symbols[INPUT_PACKETSIZE];
    BOOL done;
};

// One record per report: the state with report id <id> fired on the symbol
// at <pos>. reportmap.txt names the state behind each id.
// In the terminating record valid is 0 and pos is the number of records the
// automata produced, which exceeds the number stored if the output was full.
struct Match
{
    UINT pos;   // offset of the reporting symbol in the input, after the mask
    USHORT id;  // report id
    UBYTE reserved;
    UBYTE valid;
};

// 8 matches (8 bytes per match) = 64 bytes = 512 bits wide
struct MatchPack
{
    Match matches[OUTPUT_PACKETSIZE];
};

#endif
