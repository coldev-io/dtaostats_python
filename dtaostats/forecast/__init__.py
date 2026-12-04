"""The forecast beside the block loop. The chain's own forecast (dtaostats.chain.forecast) runs in child processes;
each block file shows the newest finished run.

adapter: one block's snapshot as the forecast's input. runner: the runs and their child processes. publish: which run
a block file shows, and how. legacy: today's yield and price-drop keys and columns from the forecast. state: the last
finished run on disk, so a restart keeps it.
"""
