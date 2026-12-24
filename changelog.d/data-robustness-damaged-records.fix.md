**Damaged records.** One unreadable record in the database no longer stops the start of EOS. It is
reported, skipped and kept. A `measurement.json` that cannot be read is kept as
`measurement.json.invalid-<time>` instead of being overwritten by the next save.
