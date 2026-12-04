"""
fastserver.py — a local web server that is ready at once.

http.server's HTTPServer.server_bind() asks the network for this computer's full name (socket.getfqdn) before the server
can be used. On a Mac whose name lookup is slow that takes half a minute or more (it did on the GitHub test Macs: the
app's own pages would have opened late). Nothing in G.I.L. uses that name, so it is not asked for.
"""
import socketserver
from http.server import ThreadingHTTPServer


class QuickHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = host, port
