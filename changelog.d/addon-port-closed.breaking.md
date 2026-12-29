**The Home Assistant add-on no longer publishes the port 8503.** EOS has no login, so everyone in your
network could use it. Integrations in Home Assistant now need the internal address
`http://ec9bffb2-eos:8503`. Change it before the update if yours uses `http://homeassistant.local:8503` or
the IP address of Home Assistant; otherwise it no longer reaches EOS. In EOS Energiezentrale you find it
under **Configure → Connection**. If a program outside of Home Assistant uses EOS, enter `8503` as the host
port of `8503/tcp` in the network settings of the add-on after the update. A host port that you
saved there yourself stays. EOSdash still opens through Home Assistant. Docker and other installations do
not change.
