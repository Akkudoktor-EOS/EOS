**EOS could stop completely with the LMDB database.** If one part of EOS used a part of the database for
the first time while another one was writing, EOS could freeze until a restart. They now wait for each
other.
