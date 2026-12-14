# AEMET Antarctic API

A Python web API for historical weather observations from AEMET's two Spanish Antarctic stations, Juan Carlos I and Gabriel de Castilla. A scheduled sync copies the observations into PostgreSQL, and the API serves raw measurements and Europe/Madrid hourly, daily and monthly aggregates from that store, so repeated requests add no traffic to AEMET.

Setup and usage arrive with the code.
