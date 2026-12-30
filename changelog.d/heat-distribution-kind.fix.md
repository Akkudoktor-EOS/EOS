**A saved heat distribution with air or water can be read again.** The configuration file did not contain the
`kind` of `thermal.zones.<id>.distribution`. EOS refused such a file and started with the default
configuration. EOS now saves the `kind`, and adds it when it reads a file or a backup of an earlier version
([#2000](https://github.com/Akkudoktor-EOS/EOS/issues/2000)).
