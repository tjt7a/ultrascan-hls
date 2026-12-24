// Compiled-automaton kernel: the dataflow shell around generated automata.
//
// Derived from the ReLev kernel (MIT License, Copyright (c) 2025 Tommy Tracy II,
// University of Virginia).
//
//   read_input -> splitter -> automata_stage -> write_result
//
// automata_stage comes from automata_gen_body.hpp. Each group there is one
// process whose enable bits are carried by an II=1 loop over the symbols, so
// the automaton advances exactly once per symbol no matter how the FIFOs
// around it stall. The same stage aggregates the groups' reports into one
// stream of match records.

#include "krnl_automata.hpp"

#include "automata_gen_body.hpp"

// Read Data from Global Memory and write into Stream inStream
static void read_input(InputPack *in, hls::stream<InputPacket> &outStream, int num_input_bytes)
{
    InputPacket inPacket = {};

    // Break the total input into large enough bursts to amortize read cost
    UINT num_burst_reads = (num_input_bytes / IO_READ_BURST);

    for (UINT burst = 0; burst < num_burst_reads; burst++)
    {
        InputPack inBurst = in[burst];

        for (int packet_i = 0; packet_i < IO_READ_BURST / INPUT_PACKETSIZE; packet_i++)
        {
#pragma HLS pipeline II = 1
            int packet_offset = (packet_i * INPUT_PACKETSIZE);

            for (int symbol = 0; symbol < INPUT_PACKETSIZE; symbol++)
            {
                inPacket.symbols[symbol] = inBurst.symbols[packet_offset + symbol];
            }

            inPacket.done = false;
            outStream << inPacket;
        }
    }

    // We're done
    inPacket.done = true;
    outStream << inPacket;
}

// Duplicate the input packets among all groups
static void splitter(hls::stream<InputPacket> &inStream, hls::stream<InputPacket> inStreamArray[NUM_GROUPS])
{
    InputPacket inPack;
    while (1)
    {
#pragma HLS pipeline II = 1
        inStream.read(inPack);

        for (int group = 0; group < NUM_GROUPS; group++)
        {
#pragma HLS UNROLL
            inStreamArray[group].write(inPack);
        }

        if (inPack.done)
        {
            break;
        }
    }
}

// Read result from matchStream and write the result to Global Memory.
// Never writes more than max_out_packs packs: once only the last pack is
// left, records are counted but dropped, and the terminating record carries
// the count so the host can tell.
static void write_result(MatchPack *out, hls::stream<Match> &matchStream, int max_out_packs)
{
    UINT next_index = 0;
    UINT total = 0;
    UINT last_pack = max_out_packs - 1;
    ap_uint<4> match_i = 0;
    Match match;
    MatchPack matchpack = {};

    while (1)
    {
#pragma HLS pipeline II = 1
        matchStream.read(match);

        if (match.valid == 0)
        {
            match.pos = total;
            matchpack.matches[match_i] = match;
            out[next_index] = matchpack;
            break;
        }

        total += 1;
        if (next_index < last_pack)
        {
            matchpack.matches[match_i] = match;
            match_i += 1;
            if (match_i == OUTPUT_PACKETSIZE)
            {
                out[next_index] = matchpack;
                next_index += 1;
                matchpack = {};
                match_i = 0;
            }
        }
    }
}

extern "C"
{
    void krnl_automata(InputPack *in, MatchPack *out, int num_input_bytes, int max_out_packs)
    {
#pragma HLS INTERFACE mode = m_axi depth = 1024 port = in bundle = gmem0
#pragma HLS INTERFACE mode = m_axi depth = 1024 port = out bundle = gmem1
#pragma HLS INTERFACE ap_ctrl_chain port = return

        hls::stream<InputPacket, 16> inStream("input_stream");
        hls::stream<InputPacket, 4> inStreamArray[NUM_GROUPS];
        hls::stream<Match, 16> matchStream("match_stream");

#pragma HLS dataflow
        read_input(in, inStream, num_input_bytes);
        splitter(inStream, inStreamArray);
        automata_stage(inStreamArray, matchStream);
        write_result(out, matchStream, max_out_packs);
    }
}
