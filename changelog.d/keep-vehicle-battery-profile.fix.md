**Battery profile of an electric vehicle.** A vehicle that selects `generic-lfp` keeps it. The
configuration file lost this selection, because it is the default profile of a home battery: the
vehicle used `generic-ev` after a restart, a restore or an upgrade of EOS. If you selected
`generic-lfp` for a vehicle before, check the setting and select it again. Saving no longer adds
`battery_profile: generic-ev` to a vehicle that names no profile.
