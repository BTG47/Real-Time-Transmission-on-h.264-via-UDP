#!/usr/bin/env python3
# -*- coding: utf-8 -*-

#
# SPDX-License-Identifier: GPL-3.0
#
# GNU Radio Python Flow Graph
# Title: BladeRF TX over ZMQ PDU (H.264 via GNU Radio)
# Description: Reference TX flowgraph: receives an H.264 PMT PDU (pmt::serialize_str(cons(dict, u8vector))) over ZMQ PULL on tcp://127.0.0.1:5555, feeds the framed PDU (built in radio/framing.py) to an idle-fill block that keeps the transmitter continuous (frames or 0101 idle bits), applies GMSK (8 sps, bt 0.3) and transmits with a BladeRF at 2.45 GHz / 20 Msps.
# GNU Radio version: 3.10.12.0

from gnuradio import digital
from gnuradio import gr
from gnuradio.filter import firdes
from gnuradio.fft import window
import sys
import signal
from argparse import ArgumentParser
from gnuradio.eng_arg import eng_float, intx
from gnuradio import eng_notation
from gnuradio import zeromq
import bladeRF
import time
import threading
import tx_bladerf_idle_fill_0 as idle_fill_0  # embedded python block




class tx_bladerf(gr.top_block):

    def __init__(self):
        gr.top_block.__init__(self, "BladeRF TX over ZMQ PDU (H.264 via GNU Radio)", catch_exceptions=True)
        self.flowgraph_started = threading.Event()

        ##################################################
        # Blocks
        ##################################################

        self.zeromq_pull_msg_source_0 = zeromq.pull_msg_source('tcp://127.0.0.1:5555', 100, False)
        self.idle_fill_0 = idle_fill_0.blk(max_queue=32)
        self.idle_fill_0.set_max_output_buffer(4096)
        self.digital_gmsk_mod_0 = digital.gmsk_mod(
            samples_per_symbol=8,
            bt=0.3,
            verbose=False,
            log=False,
            do_unpack=False)
        self.bladeRF_sink_0 = bladeRF.sink(
            args="numchan=" + str(1)
                 + ",metadata=" + 'False'
                 + ",bladerf=" +  str('0')
                 + ",verbosity=" + 'warning'
                 + ",feature=" + 'default'
                 + ",sample_format=" + '16bit'
                 + ",fpga=" + str('')
                 + ",fpga-reload=" + 'False'
                 + ",use_ref_clk=" + 'False'
                 + ",ref_clk=" + str(int(10e6))
                 + ",buflen=" + str(int(4096))
                 + ",buffers=" + str(int(32))
                 + ",in_clk=" + 'ONBOARD'
                 + ",out_clk=" + str(False)
                 + ",use_dac=" + 'False'
                 + ",dac=" + str(10000)
                 + ",xb200=" + 'none'
                 + ",tamer=" + 'internal'
                 + ",sampling=" + 'internal'
                 + ",lpf_mode="+'disabled'
                 + ",smb="+str(int(38.4e6))
                 + ",dc_calibration="+'LPF_TUNING'
                 + ",trigger0="+'False'
                 + ",trigger_role0="+'master'
                 + ",trigger_signal0="+'J51_1'
                 + ",trigger1="+'False'
                 + ",trigger_role1="+'master'
                 + ",trigger_signal1="+'J51_1'
                 + ",bias_tee0="+'False'
                 + ",bias_tee1="+'False'


        )
        self.bladeRF_sink_0.set_sample_rate(80e5)
        self.bladeRF_sink_0.set_center_freq(2.465e9,0)
        self.bladeRF_sink_0.set_bandwidth(20e6,0)
        self.bladeRF_sink_0.set_gain(66, 0)
        self.bladeRF_sink_0.set_if_gain(20, 0)


        ##################################################
        # Connections
        ##################################################
        self.msg_connect((self.zeromq_pull_msg_source_0, 'out'), (self.idle_fill_0, 'pdus'))
        self.connect((self.digital_gmsk_mod_0, 0), (self.bladeRF_sink_0, 0))
        self.connect((self.idle_fill_0, 0), (self.digital_gmsk_mod_0, 0))





def main(top_block_cls=tx_bladerf, options=None):
    tb = top_block_cls()

    def sig_handler(sig=None, frame=None):
        tb.stop()
        tb.wait()

        sys.exit(0)

    signal.signal(signal.SIGINT, sig_handler)
    signal.signal(signal.SIGTERM, sig_handler)

    tb.start()
    tb.flowgraph_started.set()

    try:
        input('Press Enter to quit: ')
    except EOFError:
        pass
    tb.stop()
    tb.wait()


if __name__ == '__main__':
    main()
