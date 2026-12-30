**Stop.** A save of the predictions that fails, or that waits for a slow download of a forecast,
no longer prevents the save of the measurements and the cache, nor the shutdown. A slow disk no
longer delays the stop without end. The periodic save of the measurements does not wait for the
predictions. EOS waits at most 30 s for running requests; Docker Compose and the Home Assistant
add-on grant 60 s instead of 10 s for the stop.
