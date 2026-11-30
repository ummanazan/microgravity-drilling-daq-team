"""PC side of the logger's command channel (orbital-cmd/2, firmware 0.4.1, and
orbital-cmd/1, firmware 0.4.0; team rule 2026-11-22: allowlisted commands only).

proto.py         requests, replies and the Python twin of the firmware's request parser (cmd_proto.cpp)
client.py        CardClient: one request at a time, checked replies
download.py      verified, restartable session downloads into the sessions folder next to the data folder
link.py          SerialLink (command line, opens the port) and AcquisitionLink (the app's open connection)
webapi.py        the Connect tab's "Card on the Teensy" service
fake_device.py   a SYNTHETIC pretend 0.4.1 (or 0.4.0) logger for tests and the rehearsal
__main__.py      python -m tools.daqlink info | sessions | files | download | put-config | compare | vectors-header
"""
