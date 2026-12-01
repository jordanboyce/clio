"""Research automation for Clio: approved sources in, verified searchable evidence out.

An optional client of Clio's registered-app API (/api/v1). It is not part of
Clio's runtime and Clio does not import it. Standard library only, so the same
code runs from a shell, inside Airflow's image, and at a site with no route to
a package index. docs/RESEARCH_AUTOMATION.md is the contract it follows.
"""

__version__ = "0.1.0"
