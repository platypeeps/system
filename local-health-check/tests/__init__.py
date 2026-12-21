import os

# Swap's second sample comes 30 s after the first; on a machine with much swap
# in use every `check` run of these suites would pay that (sd:15205).
os.environ["HEALTH_CHECK_SWAP_WAIT"] = "0"
