"""Routing admin — fully retired under the Option A refactor.

The PrinterProfile model is dropped (lane G slice E): print settings live on
each PaperStock's own print preset (see ``apps/estimates/admin.py``), and
bookmarked ``/admin/routing/printerprofile/`` URLs redirect to the Paper
Stocks screen (see ``core/admin_site.py``). No models are registered here.
"""
