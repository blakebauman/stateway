"""Knowledge sources: the search result format and a folder-of-files source."""

from .folder import ACCESS_FILE, AccessRule, FolderSource
from .results import KNOWLEDGE_SCHEMA, USER_META, Passage, SearchResults, present
from .server import build_folder_server, serve_folder

__all__ = [
    "ACCESS_FILE",
    "KNOWLEDGE_SCHEMA",
    "USER_META",
    "AccessRule",
    "FolderSource",
    "Passage",
    "SearchResults",
    "build_folder_server",
    "present",
    "serve_folder",
]
