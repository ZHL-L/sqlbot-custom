"""No credentials in healthcheck output. Test all three managed services."""
import socket
import urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open('http://127.0.0.1:8000/', timeout=5) as response:
    assert response.status == 200
with opener.open('http://127.0.0.1:3000/', timeout=5) as response:
    assert response.status == 200
with socket.create_connection(('127.0.0.1', 8001), timeout=5):
    pass
