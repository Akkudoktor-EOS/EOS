If another program locks the SQLite database, saving the predictions takes at most about 5 seconds
again, not 5 seconds for each provider with new data. The predictions could not be updated in that
time. No data is lost: the next save writes the changes.
