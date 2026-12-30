**Former setting names for an electric vehicle.** A client that uses the names of 0.4.0rc3, e.g.
`max_charge_power_w`, can now set them for a vehicle on its default profile `generic-ev`. EOS refused
them there and asked for the new fields. It still asks for the new fields if `max_charge_power_w`
would overwrite a charge and a discharge limit that differ, also if only one of them is set. For a
vehicle that selects another profile, also `generic-lfp`, it now asks for the new fields as well.
