# Compiled automata on the ReLev dataflow kernel. See README.md.
#
#   make gen     NAME=jpeg3 [ANML=...]       generate HLS C++ into build/<NAME>/gen
#   make simtest NAME=jpeg3 INPUT=<file>     run in software, compare with VASim
#   make xo      NAME=jpeg3                  HLS synthesis (v++ -c)
#   make xclbin  NAME=jpeg3                  place and route (about 2 hours)
#   make host                                build/host.exe, the same for every design
#   make hwtest  NAME=jpeg3 INPUT=<file>     run on the card, compare with VASim
#   make clean   NAME=jpeg3                  remove build/<NAME>, bitstream included
#
# Add SILENCE=<file of STE ids> to simtest/hwtest to mask report states off.
# xo, xclbin, host and hwtest need the tools loaded: source env.sh

NAME ?= jpeg3

# Where the benchmark automata live; ANML may be several files or a glob
AUTOMATAZOO ?= /home/tjt7a/src/AutomataZoo
ANML_jpeg3 := automata/jpeg3.anml
ANML_syntax := automata/syntax.anml
ANML_filecarver := $(AUTOMATAZOO)/FileCarving/benchmarks/automata/file_carver.anml
ANML_snort100 := $(AUTOMATAZOO)/Snort/benchmarks/automata/smaller_split/split_automata_*.anml
ANML_snort := $(AUTOMATAZOO)/Snort/benchmarks/automata/snort.anml
ANML ?= $(ANML_$(NAME))
ANML_FILES := $(sort $(wildcard $(ANML)))
# What VASim is run on to check the results: the original files
VERIFY_ANML ?= $(ANML_FILES)
GROUP_STATES ?= 512
GROUP_REPORTS ?= 128
# Optional file of report states (STE ids, one per line) to mask off at run time
SILENCE ?=
HLS_CLOCK ?= 500000000
TARGET := hw
DEVICE ?= /opt/xilinx/platforms/xilinx_u280_gen3x16_xdma_1_202211_1/xilinx_u280_gen3x16_xdma_1_202211_1.xpfm
HLS_INCLUDE ?= /tools/Xilinx/Vitis_HLS/2023.2/include

B := build/$(NAME)
GEN := $(B)/gen
XO := $(B)/automata.$(TARGET).xo
XCLBIN := $(B)/automata.$(TARGET).xclbin
SIM := $(B)/sim
HOST_EXE := build/host.exe

VPP := $(XILINX_VITIS)/bin/v++
VPP_OPTS := -s -t $(TARGET) --platform $(DEVICE)
VPP_OPTS += --temp_dir $(B)/all_builds --report_dir $(B)/all_logs --log_dir $(B)/all_logs

.PHONY: gen sim simtest xo xclbin host hwtest clean

gen: $(GEN)/automata_gen.hpp

$(GEN)/automata_gen.hpp: $(ANML_FILES) gen/anml2hls.py
	@test -n "$(ANML_FILES)" || (echo "No ANML files for NAME=$(NAME); set ANML=" >&2; exit 1)
	python3 gen/anml2hls.py $(ANML_FILES) --outdir $(GEN) --group-states $(GROUP_STATES) --group-reports $(GROUP_REPORTS)

sim: $(SIM)

KERNEL_SRC := kernel/krnl_automata.cpp kernel/krnl_automata.hpp kernel/records.hpp

$(SIM): $(GEN)/automata_gen.hpp $(KERNEL_SRC) test/sim_main.cpp host/decode.hpp
	g++ -O1 -std=c++14 -w -I$(HLS_INCLUDE) -I$(GEN) -Ikernel -Ihost -o $@ kernel/krnl_automata.cpp test/sim_main.cpp

simtest: $(SIM)
	$(SIM) $(INPUT) $(GEN)/reportmap.txt $(B)/sim_reports.txt "$(SILENCE)"
	@test/compare.sh $(INPUT) $(B)/sim_reports.txt "$(SILENCE)" $(VERIFY_ANML)

xo: $(XO)

$(XO): $(GEN)/automata_gen.hpp $(KERNEL_SRC)
	$(RM) $@
	$(VPP) $(VPP_OPTS) -c --hls.clock $(HLS_CLOCK):krnl_automata -k krnl_automata -I$(GEN) -Ikernel -o $@ kernel/krnl_automata.cpp

xclbin: $(XCLBIN)

$(XCLBIN): $(XO)
	$(VPP) $(VPP_OPTS) --config kernel/HBM_connectivity.cfg -l -o $@ $(XO)

host: $(HOST_EXE)

$(HOST_EXE): host/host.cpp host/decode.hpp kernel/records.hpp
	mkdir -p build
	g++ -O2 -std=c++14 -I$(XILINX_XRT)/include -Ikernel -Ihost -o $@ host/host.cpp -L$(XILINX_XRT)/lib -lxrt_coreutil -lrt -luuid -pthread

hwtest: $(HOST_EXE)
	$(HOST_EXE) $(XCLBIN) $(INPUT) $(GEN)/reportmap.txt $(B)/hw_reports.txt "$(SILENCE)"
	@test/compare.sh $(INPUT) $(B)/hw_reports.txt "$(SILENCE)" $(VERIFY_ANML)

clean:
	rm -rf $(B)
