**Avoid hours with a loaded transformer (off by default).** With `gridload.planning.enabled` the
planner adds a surcharge to drawing power at a high expected load of the local transformer, and to
feeding in at a high expected feedback. It needs a model learned from a measurement at the
transformer. The plan can become more expensive; the reported costs stay those of your tariff.
