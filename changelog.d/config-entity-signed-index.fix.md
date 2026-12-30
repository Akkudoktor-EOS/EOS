**Home Assistant config entity for a list item by a negative index.** A Home Assistant config
entity whose path ends with a signed list index, e.g. `.../load_profile_power_w/-1` for the last
item, now has its unit converted like a plain index. Before, the value was stored in the entity's
unit without conversion.
