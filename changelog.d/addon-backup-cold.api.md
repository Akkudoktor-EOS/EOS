**Pause the database for a backup.** `POST /v1/admin/database/pause` stops the writes to the database,
so that you can copy its files while EOS runs, and `POST /v1/admin/database/resume` allows them again.
Meanwhile `POST /v1/admin/database/save` and `POST /v1/admin/database/vacuum` answer with 409.
