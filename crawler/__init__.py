"""Crawler for datta.ir (Iranian legal documents library).

The crawler uses the same JSON API the website's own frontend uses:

* ``GET /api/ui/documents`` — paginated listing (metadata, no article text)
* ``GET /api/ui/documents/<id>`` — full document, including every article

See README.md for the field mapping (نوع سند / موضوعات) and usage.
"""

__version__ = "1.0.0"
