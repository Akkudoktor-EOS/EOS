**Stop.** A failed save of the predictions no longer prevents the save of the measurements and the
cache, nor the shutdown. EOS waits at most 30 s for running requests; Docker Compose and the Home
Assistant add-on grant 60 s instead of 10 s for the stop.
