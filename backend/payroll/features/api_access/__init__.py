"""Client companies and their access to the public API.

Owns: who a client company is (ApiClient), its secret keys (ApiKey), and the rules every
public API request passes: authenticate the Bearer key, rate-limit per client, and the daily
job quota. Other features build their endpoints on api_access.http.ApiView and get all of
this for free; they never read keys or headers themselves.
"""
