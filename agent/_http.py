"""HTTP requests restricted to the explicitly configured endpoint."""
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def urlopen(request, timeout=30, context=None):
    """Reject redirects, including cross-origin and HTTPS downgrade responses."""
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=context))
    return opener.open(request, timeout=timeout)
