**Generic battery power limit warning.** When a battery or electric vehicle uses a generic profile
(such as `generic-lfp` or `generic-ev`) without an own power limit and `profile_adjustment` does
not set one, EOS logs a warning whenever the 5000 W default lowers the power of the profile, naming
the device and the `profile_adjustment` setting to set
([#1987](https://github.com/Akkudoktor-EOS/EOS/issues/1987)).
