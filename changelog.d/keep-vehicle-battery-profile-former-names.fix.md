**Former setting names for an electric vehicle.** A client that uses the names of 0.4.0rc3 can now
change `max_charge_power_w` of a vehicle on its default profile `generic-ev`, or replace such a
vehicle. EOS refused this and asked for the new fields. It still does if the charge and the discharge
limit of the vehicle differ, also if only one of them is set, and it now does for a vehicle that
selects `generic-lfp`.
