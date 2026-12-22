"""Routing admin — retired under the Option A refactor.

PrinterProfile's admin screen is retired: print settings now live on each
PaperStock's own print preset (see ``apps/estimates/admin.py``). The
PrinterProfile model remains for the runtime cutover/retirement lane, and
bookmarked ``/admin/routing/printerprofile/`` URLs redirect to the Paper
Stocks screen (see ``core/admin_site.py``).
"""
