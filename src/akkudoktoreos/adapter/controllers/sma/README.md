# SMA device controllers

Developer notes. How to prepare, connect and configure the devices, and what the controllers
provide, is on the device pages of the documentation:

- [SMA Energy Meter](../../../../../docs/akkudoktoreos/adapter/control/smaenergymeter.md)
  (`sma:energy-meter`)
- [SMA Sunny Tripower Smart Energy](../../../../../docs/akkudoktoreos/adapter/control/smastpe.md)
  (`sma:sunny-tripower-smart-energy`)

How to add or change a controller: `docs/develop/devicecontroller.md`.

## Files

- `smaspeedwire.py`: Speedwire packet and tag parser, OBIS decoder and UDP multicast listener of
  the SMA Energy Meter protocol. `python -m akkudoktoreos.adapter.controllers.sma.smaspeedwire` prints the
  decoded telegrams.
- `smaenergymeter.py`: controller `sma:energy-meter` on top of the listener.
- `smastpe.py`: controller `sma:sunny-tripower-smart-energy`: settings, control thread, mode
  mapping and register access. The module docstring describes the control methods.
- `smastpepid.py`: grid power controller (PID) and PV limiter of the STP-SE.
- `smastpediagnostics.py`: diagnostics tool of the STP-SE, not used by EOS.
- Tests: `tests/test_adaptcontrolsmaspeedwire.py`, `test_adaptcontrolsmaenergymeter.py`,
  `test_adaptcontrolsmastpe.py`, `test_adaptcontrolsmastpepid.py`,
  `test_adaptcontrolsmastpediagnostics.py`.

## Speedwire decoder

Independent implementation of the published SMA Energy Meter protocol:
[EMETER-Protokoll-TI-en-10](https://developer.sma.de/fileadmin/content/www.developer.sma.de/docs/EMETER-Protokoll-TI-en-10.pdf).
It does not include code copied from GPL implementations.

- Structure: outer SMA tag envelope, Tag0, SMA Net 2 tag, protocol ID `0x6069`, meter address,
  wrapping millisecond ticker, and OBIS/value records.
- The ticker is a device-relative millisecond counter, not a Unix timestamp. `received_at` is the
  local UTC receive time.
- Unknown standard measurement indexes are consumed and omitted from the named measurements.
  Unsupported measurement types are rejected rather than guessed.
- Energy counters are converted from watt-seconds to kWh (kvarh, kVAh); power stays in W, current
  and voltage are converted from mA and mV, the power factor is divided by 1000.
- The test telegrams are synthetic: they test the parser mechanics, not a capture of a real
  meter.

## STP-SE registers

Register reference used:
[ha-modbus-akku-adapter](https://github.com/Optic00/ha-modbus-akku-adapter/blob/main/docs/modbus-register-referenz.md)
(community). The diagnostics tool reads every register the controller uses and further status
registers, decoded and with the raw words.
