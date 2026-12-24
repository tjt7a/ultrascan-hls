# ultrascan-hls

Compiles homogeneous automata (ANML, STEs only) to a Vitis HLS kernel for the
Alveo U280. The automaton is generated as HLS C++ and dropped into a dataflow
kernel derived from ReLev, so no hand-written RTL is involved.

The automaton's enable bits are a loop-carried variable of an II=1 loop over
the input symbols. One loop iteration is one symbol by construction, and a
stalled FIFO stalls the state with it.

## Layout

| Path | What it is |
|---|---|
| `gen/anml2hls.py` | Generator: ANML in, HLS C++ plus a report map out |
| `kernel/` | The fixed dataflow shell and the record layouts shared with the host |
| `host/` | XRT host; writes reports in VASim's format |
| `test/` | Software run of the kernel and the comparison against VASim |
| `automata/` | Small automata kept in the repo |
| `build/` | All output, one directory per design (not tracked) |

## Requirements

- Vitis 2023.2 and XRT with the U280 platform `xilinx_u280_gen3x16_xdma_1_202211_1`
  (`env.sh` holds the install paths; `DEVICE` in the Makefile the platform).
  `gen` and `simtest` need only Python 3, g++ and the Vitis HLS headers
  (`HLS_INCLUDE`).
- [VASim](https://github.com/tjt7a/VASim) for the comparisons; set `VASIM`
  to the binary.
- [AutomataZoo](https://github.com/tjt7a/AutomataZoo) for the benchmark
  presets; set `AUTOMATAZOO` to the checkout.

The defaults for these paths are those of the machine the results were
produced on.

## Flow

```
source env.sh                              # Vitis 2023.2 and XRT
make simtest NAME=jpeg3 INPUT=<file>       # generate, run in software, compare with VASim
make xo      NAME=jpeg3                    # HLS synthesis
make xclbin  NAME=jpeg3                    # place and route, about 2 hours
make host
make hwtest  NAME=jpeg3 INPUT=<file>       # run on the card, compare with VASim
```

`simtest` and `hwtest` run VASim on the original ANML files, so they check
the generator's ANML parsing as well as the kernel.

`NAME` selects a preset in the Makefile (`jpeg3`, `syntax`, `filecarver`,
`snort100`, `snort`); the benchmark presets read from `AUTOMATAZOO`. `syntax`
is a small automaton covering the start types and symbol-set notations, for
software checks of the generator. For anything else
pass `ANML=<file or glob>`. Add `SILENCE=<file of STE ids>` to `simtest` or
`hwtest` to mask report states off for that run without rebuilding.

## How it works

- **Groups.** Connected components are packed into groups of at most 512
  states (`GROUP_STATES`). Each group is one dataflow process. HLS time grows
  much faster than linearly with group size, so small groups matter.
- **Report aggregation.** Following the Ultrascan report aggregator (RAGG), a
  group's report vector is cut into slices of up to 64 bits. A slice is
  latched into its FIFO only on symbols where one of its enabled reports
  fires. A serializer outside the symbol loop emits one
  `{position, report id}` record per set bit, and a tree of 8-input arbiters
  merges the records at one per clock.
- **Report mask.** The input begins with one mask bit per report id. The host
  builds it; the kernel applies it before aggregation.
- **Output guard.** The kernel takes the output capacity, never writes past
  it, and reports how many records it produced, so a small buffer is detected.

## Results on the U280

Vitis 2023.2, platform `xilinx_u280_gen3x16_xdma_1_202211_1`. Reports are
compared with VASim on the same automaton and input.

| Design | States | HLS synthesis | Place and route | Kernel clock | Board test vs VASim | Kernel throughput |
|---|---|---|---|---|---|---|
| `jpeg3` (`FF D8 FF`) | 3 | 52 s | 1 h 35 m | 300 MHz | 65 MB, 12 reports, identical | 299 MB/s |
| `filecarver` | 2,663 | 8 m 29 s | 1 h 40 m | 300 MHz | 65 MB, 15 reports, identical | 299 MB/s |
| `snort100` (100 subgraphs) | 8,541 | 14 m 49 s | 1 h 47 m | 300 MHz | 29 MB pcap, 230,496 reports, identical | 299 MB/s |

The kernel consumes one symbol per clock, so throughput is the clock rate.
300 MHz is the platform's kernel clock, which all three designs met; it is a
floor on what they reach, not a measured ceiling. Throughput is input bytes
over the kernel's run time, without the transfers to and from the card
(about 228 MB/s with them).

## Limits

- STEs only: counters and boolean elements are rejected.
- Two differences from VASim, which treats a newline as the end of one data
  stream and the start of the next. Start-of-data states are enabled for the
  first symbol of the input only, where VASim re-enables them after every
  newline. `high-only-on-eod` is ignored with a warning, so such a state
  reports whenever it matches. None of the three designs has a start-of-data
  state. `snort100` has two end-of-data report states; neither fired on the
  test input, so its comparison did not exercise this.
- At most 65,536 report states, and under 2 GB of input per kernel run.
- Full Snort (202,043 states, the `snort` preset) has not been built. The
  splitter fans the input out to every group from one stage.
- No input has stressed dense reporting. The arbiters use fixed priority, so
  under sustained load low-priority groups wait; results stay correct because
  a full FIFO stalls the automaton.
- The host zero-pads the input to 64 bytes and drops reports that fall in the
  padding.

## History

The 2022-23 attempts wrapped generated Ultrascan Verilog as a Vitis HLS RTL
blackbox. They never produced a correct automaton result on hardware: HLS
scheduled the blackbox call at II = 4 and held its clock enable for three of
every four cycles, so the automaton advanced about three times per input
byte. The tracked part of that work (the Xilinx examples it started from and
the Ultrascan blackbox kernel) is in this repository's history, up to commit
`ddc9934`.

The kernel shell is derived from the ReLev kernel (MIT License, Copyright (c)
2025 Tommy Tracy II, University of Virginia).
