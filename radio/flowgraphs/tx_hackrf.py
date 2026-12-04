#!/usr/bin/env python3
# -*- coding: utf-8 -*-

#
# SPDX-License-Identifier: GPL-3.0
#
# GNU Radio Python Flow Graph
# Title: HackRF TX over ZMQ PDU (H.264 via GNU Radio)
# Description: TX flowgraph HackRF: recibe un PDU PMT de H.264 (pmt::serialize_str(cons(dict, u8vector))) por ZMQ PULL en tcp://127.0.0.1:5555, lo pasa (ya enmarcado por radio/framing.py) a un bloque idle fill que mantiene el TX continuo (tramas o bits de relleno 0101), aplica GMSK (8 sps, bt 0.3) y transmite con un HackRF vía gr-osmosdr a 2.45 GHz / 20 Msps. Se selecciona con TX_MODE="hackrf" en config.py.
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
import osmosdr
import time
import threading
import tx_hackrf_idle_fill_0 as idle_fill_0  # embedded python block




class tx_hackrf(gr.top_block):

    def __init__(self):
        gr.top_block.__init__(self, "HackRF TX over ZMQ PDU (H.264 via GNU Radio)", catch_exceptions=True)
        self.flowgraph_started = threading.Event()

        ##################################################
        # Blocks
        ##################################################

        self.zeromq_pull_msg_source_0 = zeromq.pull_msg_source('tcp://127.0.0.1:5555', 100, False)
        self.osmosdr_sink_0 = osmosdr.sink(
            args="numchan=" + str(1) + " " + 'hackrf=0'
        )
        self.osmosdr_sink_0.set_time_unknown_pps(osmosdr.time_spec_t())
        self.osmosdr_sink_0.set_sample_rate(80e5)
        self.osmosdr_sink_0.set_center_freq(2.465e9, 0)
        self.osmosdr_sink_0.set_freq_corr(0, 0)
        self.osmosdr_sink_0.set_gain(14, 0)
        self.osmosdr_sink_0.set_if_gain(20, 0)
        self.osmosdr_sink_0.set_bb_gain(20, 0)
        self.osmosdr_sink_0.set_antenna('', 0)
        self.osmosdr_sink_0.set_bandwidth(3.5e6, 0)
        self.idle_fill_0 = idle_fill_0.blk(max_queue=32)
        self.idle_fill_0.set_max_output_buffer(4096)
        self.digital_gmsk_mod_0 = digital.gmsk_mod(
            samples_per_symbol=8,
            bt=0.3,
            verbose=False,
            log=False,
            do_unpack=False)


        ##################################################
        # Connections
        ##################################################
        self.msg_connect((self.zeromq_pull_msg_source_0, 'out'), (self.idle_fill_0, 'pdus'))
        self.connect((self.digital_gmsk_mod_0, 0), (self.osmosdr_sink_0, 0))
        self.connect((self.idle_fill_0, 0), (self.digital_gmsk_mod_0, 0))





def main(top_block_cls=tx_hackrf, options=None):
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
