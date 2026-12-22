"""Routing models.

The PrinterProfile model was dropped in lane G slice E (migration
routing/0009): print settings now live on each PaperStock's own print preset
(see ``apps/estimates/models.py``). This module intentionally defines no
models; historical migrations still reference the retired table through
Django's migration state.
"""
