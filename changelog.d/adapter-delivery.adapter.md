**An adapter that fails no longer stops the others.** With Node-RED unreachable the MQTT adapter
published nothing, and the Home Assistant adapter had already left its entities to MQTT, so no
new instruction arrived anywhere.
