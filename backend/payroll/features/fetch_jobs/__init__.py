"""The public fetch services: AIS, filed returns, and both in one login.

A client company submits a job (POST), follows it (GET or the webhook) and downloads the
files for 3 hours. Jobs run on the existing tax-fetch engine, reached only through the
FetchQueue / FetchReader ports (gateway.TaxFetchGateway is the adapter), in the client's own
workspace. The engine never imports this feature: it announces run_finished and lifecycle.py
listens.
"""
