**No `htmx:historyCacheError` in the console after many searches on the Config page.** The
history cache of htmx in the session storage of the browser keeps 2 pages, not 10. A page of the
Config page has about 1 million characters, and 6 of them did not fit into the storage. **Back**
to an older page loads that page from EOSdash.
