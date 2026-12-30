**Reserve threshold with a load margin.** The import threshold of a battery with a reserve window
no longer contains the load margin of another battery with `reserve_mode: load_margin`. Before, the
battery did not cover that much of the unplanned consumption
([#1881](https://github.com/Akkudoktor-EOS/EOS/issues/1881)).
