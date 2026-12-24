"""Access logging for the built-in Werkzeug development server."""

from urllib.parse import unquote, urlsplit

from werkzeug.serving import WSGIRequestHandler


class PortalRequestHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        # Never pass the original /start query to a formatter or log handler.
        # The request itself remains untouched for Flask's portal handler.
        target = getattr(self, "path", "")
        try:
            path = unquote(urlsplit(target).path).rstrip("/")
        except ValueError:
            path = None
        if "?" in target and path in ("/start", None):
            self.log("info", '"%s /start %s" %s %s',
                     self.command, self.request_version, code, size)
            return
        super().log_request(code, size)
