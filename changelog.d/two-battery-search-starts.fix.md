**Better plans with several batteries.** With two or more batteries that have
`pv_charge_switchable`, the plan could leave money on the table: the optimizer plans one battery at
a time, and the batteries blocked each other. Some plans were even worse than always charging from
PV. The optimizer now tries two more starting points and uses them if they save more than 1 ct. A
planning run with several such batteries takes up to about twice as long, and longer on a computer
with few cores. With one battery, or without `pv_charge_switchable`, nothing changes.
