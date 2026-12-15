"""Clio Controlled Document Sync (integrations/doc_sync).

Standalone, standard-library-only Day-2 sync worker that keeps a Clio
collection synchronized with QMS export folders, SharePoint/OneDrive libraries,
or Confluence spaces via Clio's versioned /api/v1 App API — without expanding
core Clio's attack surface or dependency footprint.
"""

__version__ = "1.0.0"
