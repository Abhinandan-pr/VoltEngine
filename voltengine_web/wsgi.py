"""WSGI config for VoltEngine RMS."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "voltengine_web.settings")
application = get_wsgi_application()
