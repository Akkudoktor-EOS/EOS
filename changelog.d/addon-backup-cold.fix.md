**Home Assistant backup with a database.** The backup of the add-on could contain a damaged LMDB or
SQLite database, because EOS wrote to it while it was copied. EOS now keeps its changes in memory
during the backup and saves them afterwards; it goes on planning. Create a new backup if you use a
database: existing ones do not change.
