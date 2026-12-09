#!/usr/bin/env python3
"""
Dataverse Publisher & Converter for Semantic Croissant Collections.

Reads DATAVERSE and DATAVERSE_TOKEN from profiles/default.env (or default.conf / .env / env vars),
fetches a Semantic Croissant collection (and optionally its child subcollections),
creates the corresponding Dataverse collection(s), and uploads each Croissant dataset
along with its metadata (.jsonld) and distribution files.

Usage:
    python3 convertors/dataverse.py https://ai.climate-adapt4eosc.eu/collections/f5bdc606-7afb-4bff-a0f9-70f75fadd7ff
    python3 convertors/dataverse.py https://ai.climate-adapt4eosc.eu/collections/f5bdc606-7afb-4bff-a0f9-70f75fadd7ff --recursive --publish
    python3 convertors/dataverse.py https://ai.climate-adapt4eosc.eu/collections/f5bdc606-7afb-4bff-a0f9-70f75fadd7ff --dry-run
"""

import argparse
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

# Default config search order (relative to repo root)
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_CANDIDATES = [
    REPO_ROOT / "profiles" / "default.env",
    REPO_ROOT / "default.conf",
    REPO_ROOT / "croissant-live.env",
    REPO_ROOT / ".env",
]


def load_config(config_path: Optional[str] = None) -> Dict[str, str]:
    """Load key=value pairs from default.conf / profiles/default.env and environment."""
    config: Dict[str, str] = {}
    candidates = [Path(config_path)] if config_path else DEFAULT_CONFIG_CANDIDATES

    for path in candidates:
        if path.is_file():
            with open(path, "r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    key = key.strip()
                    value = value.strip().strip('"').strip("'")
                    if key and key not in config:
                        config[key] = value
            # Stop at first existing file unless DATAVERSE/DATAVERSE_TOKEN still missing
            if "DATAVERSE" in config and "DATAVERSE_TOKEN" in config:
                break

    # Environment variables take precedence if set
    for key in ("DATAVERSE", "DATAVERSE_TOKEN", "DATAVERSE_CONTACT_EMAIL", "DATAVERSE_AFFILIATION"):
        if os.environ.get(key):
            config[key] = os.environ[key]

    return config


def slugify_alias(name: str, fallback: str = "collection", max_len: int = 50) -> str:
    """Generate a Dataverse-compliant alias (alphanumeric, hyphens, underscores)."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip().lower()).strip("-_")
    if not slug:
        slug = fallback
    if not slug[0].isalnum():
        slug = f"c-{slug}"
    return slug[:max_len].rstrip("-_")


def parse_dataverse_url(url: str, default_parent: str = "root") -> Tuple[str, str]:
    """Extract (server_base_url, parent_alias) from a Dataverse URL.

    Supports both bare server URLs (https://demo.dataverse.org) and
    collection URLs (https://demo.dataverse.org/dataverse/slavatest/).
    """
    parsed = urlparse((url or "").strip().rstrip("/"))
    if not parsed.scheme or not parsed.netloc:
        return (url or "").strip().rstrip("/"), default_parent
    server_url = f"{parsed.scheme}://{parsed.netloc}"
    parts = [p for p in parsed.path.split("/") if p]
    if "dataverse" in parts:
        idx = parts.index("dataverse")
        if idx + 1 < len(parts):
            return server_url, parts[idx + 1]
    return server_url, default_parent


def parse_collection_url(url: str) -> Tuple[str, str]:
    """Extract (base_url, collection_id) from a Semantic Croissant collection URL."""
    parsed = urlparse(url.strip().rstrip("/"))
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid collection URL: {url}")
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    parts = [p for p in parsed.path.split("/") if p]
    if "collections" in parts:
        idx = parts.index("collections")
        if idx + 1 < len(parts):
            return base_url, parts[idx + 1]
    raise ValueError(f"Could not extract collection ID from URL: {url}")


def normalize_vault_url(url: str, base_url: str) -> str:
    """Rewrite localhost vault URLs embedded in Croissant JSON-LD to the public base_url."""
    if not url:
        return url
    parsed = urlparse(url)
    if parsed.hostname in ("localhost", "127.0.0.1") and parsed.path.startswith("/vault"):
        return f"{base_url}{parsed.path}"
    if url.startswith("/vault"):
        return f"{base_url}{url}"
    return url


def fetch_collection(base_url: str, collection_id: str, timeout: int = 30) -> Dict[str, Any]:
    """Fetch collection metadata from Semantic Croissant API."""
    api_url = f"{base_url}/api/collections/{collection_id}"
    resp = requests.get(api_url, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def fetch_child_collections(base_url: str, parent_id: str, timeout: int = 30) -> List[Dict[str, Any]]:
    """Fetch child collections whose parent_id matches parent_id."""
    api_url = f"{base_url}/api/collections"
    resp = requests.get(api_url, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    cols = data if isinstance(data, list) else data.get("collections", [])
    return [c for c in cols if c.get("parent_id") == parent_id]


def fetch_croissant_item(base_url: str, item_id: str, timeout: int = 30) -> Optional[Dict[str, Any]]:
    """Fetch Croissant JSON-LD for a Vault item ID."""
    # Support item_id being a full URL or a Vault doc ID
    if item_id.startswith("http://") or item_id.startswith("https://"):
        url = item_id if item_id.endswith(".jsonld") else f"{item_id}.jsonld"
    else:
        clean_id = item_id.removesuffix(".jsonld").removesuffix(".md")
        url = f"{base_url}/vault/{clean_id}.jsonld"

    resp = requests.get(url, timeout=timeout)
    if resp.status_code == 200:
        try:
            return resp.json()
        except ValueError:
            return None
    return None


def build_file_cdif_1_1(
    croissant: Dict[str, Any],
    dist: Dict[str, Any],
    fname: str,
    base_url: str,
    public_base_url: Optional[str] = None,
    item_id: str = "",
) -> Dict[str, Any]:
    """Produce a CDIF 1.1 JSON-LD document for a single file in a Croissant dataset.

    First attempts to fetch CDIF 1.1 from the file's subjectOf /export endpoint
    (rewriting localhost -> base_url). Falls back to constructing a compliant
    CDIF 1.1 Discovery/Core JSON-LD document from the file & dataset metadata.
    """
    # 1. Try subjectOf /export endpoint if present
    subj = dist.get("subjectOf")
    if isinstance(subj, dict):
        export_url = subj.get("@id") or subj.get("url") or ""
        if export_url:
            parsed = urlparse(export_url)
            if parsed.hostname in ("localhost", "127.0.0.1") and parsed.path.startswith("/export"):
                query = f"?{parsed.query}" if parsed.query else ""
                export_url = f"{base_url}{parsed.path}{query}"
            try:
                r = requests.get(export_url, timeout=30)
                if r.status_code == 200:
                    payload = r.json()
                    if isinstance(payload, dict) and "@context" in payload:
                        return payload
            except Exception:
                pass

    # 2. Construct compliant CDIF 1.1 JSON-LD for this file
    pub_base = (public_base_url or base_url).rstrip("/")
    clean_id = item_id.removesuffix(".jsonld").removesuffix(".md")
    file_id = dist.get("@id") or fname
    content_url = normalize_vault_url(dist.get("contentUrl") or dist.get("url") or "", pub_base)

    # Extract any variables/fields from recordSet matching this file
    variables: List[Dict[str, Any]] = []
    for rs in croissant.get("recordSet") or []:
        if not isinstance(rs, dict):
            continue
        for fld in rs.get("field") or []:
            if not isinstance(fld, dict):
                continue
            src = fld.get("source") or {}
            fo = src.get("fileObject") or {}
            fo_id = fo.get("@id") if isinstance(fo, dict) else str(fo)
            if fo_id in (file_id, fname, "") or len(croissant.get("distribution") or []) == 1:
                var_entry: Dict[str, Any] = {
                    "@type": ["schema:PropertyValue", "cdi:InstanceVariable"],
                    "schema:name": fld.get("name") or fld.get("@id") or "",
                }
                if fld.get("description"):
                    var_entry["schema:description"] = fld["description"]
                if fld.get("dataType"):
                    var_entry["cdi:hasPhysicalDataType"] = fld["dataType"]
                if var_entry["schema:name"]:
                    variables.append(var_entry)

    cdif_doc: Dict[str, Any] = {
        "@context": {
            "schema": "https://schema.org/",
            "dcterms": "http://purl.org/dc/terms/",
            "cdif": "https://w3id.org/cdif/core/1.1/",
            "cdi": "http://ddialliance.org/Specification/DDI-CDI/1.0/RDF/",
            "cr": "http://mlcommons.org/croissant/",
        },
        "@id": f"{pub_base}/vault/doc/{clean_id}#{file_id}" if clean_id else file_id,
        "@type": ["schema:Dataset", "cdif:DiscoveryProfile"],
        "dcterms:conformsTo": [
            "https://w3id.org/cdif/core/1.1",
            "https://w3id.org/cdif/discovery/1.1",
        ],
        "schema:name": f"{fname} — {croissant.get('name') or clean_id}",
        "schema:description": dist.get("description") or croissant.get("description") or f"CDIF 1.1 metadata for {fname}",
        "schema:isPartOf": {
            "@type": "schema:Dataset",
            "@id": f"{pub_base}/vault/doc/{clean_id}" if clean_id else (croissant.get("@id") or ""),
            "schema:name": croissant.get("name") or clean_id,
        },
        "schema:distribution": [
            {
                "@type": "schema:DataDownload",
                "schema:name": fname,
                "schema:contentUrl": content_url,
                "schema:encodingFormat": dist.get("encodingFormat") or "application/octet-stream",
                **({"schema:contentSize": str(dist["contentSize"])} if dist.get("contentSize") else {}),
                **({"cr:sha256": dist.get("sha256") or dist.get("sha-256")} if (dist.get("sha256") or dist.get("sha-256")) else {}),
            }
        ],
    }
    if croissant.get("creator"):
        cdif_doc["schema:creator"] = croissant["creator"]
    if croissant.get("datePublished"):
        cdif_doc["schema:datePublished"] = croissant["datePublished"]
    if variables:
        cdif_doc["schema:variableMeasured"] = variables

    return cdif_doc


def croissant_to_dataverse_metadata(
    croissant: Dict[str, Any],
    item_id: str,
    base_url: str,
    contact_email: str = "info@codata.org",
    default_subject: str = "Earth and Environmental Sciences",
    public_base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Convert Croissant JSON-LD metadata into Dataverse Native API datasetVersion JSON."""
    clean_id = item_id.removesuffix(".jsonld").removesuffix(".md")
    pub_base = (public_base_url or base_url).rstrip("/")
    title = croissant.get("name") or croissant.get("headline") or f"Dataset {clean_id}"
    if isinstance(title, list):
        title = title[0] if title else f"Dataset {clean_id}"

    description = croissant.get("description") or f"Semantic Croissant dataset imported from {pub_base}/vault/doc/{clean_id}"
    if isinstance(description, list):
        description = "\n\n".join(str(d) for d in description if d)

    # Extract authors from creator / author
    raw_creators = croissant.get("creator") or croissant.get("author") or []
    if isinstance(raw_creators, (dict, str)):
        raw_creators = [raw_creators]

    authors = []
    seen_authors = set()
    for c in raw_creators:
        if isinstance(c, str):
            name = c.strip()
        elif isinstance(c, dict):
            name = (c.get("name") or c.get("givenName") or "").strip()
        else:
            name = ""
        if name and name not in seen_authors:
            seen_authors.add(name)
            authors.append({
                "authorName": {
                    "typeName": "authorName",
                    "multiple": False,
                    "typeClass": "primitive",
                    "value": name,
                }
            })

    if not authors:
        authors.append({
            "authorName": {
                "typeName": "authorName",
                "multiple": False,
                "typeClass": "primitive",
                "value": "Semantic Croissant AI",
            }
        })

    # Extract keywords
    raw_keywords = croissant.get("keywords") or []
    if isinstance(raw_keywords, str):
        raw_keywords = [k.strip() for k in raw_keywords.split(",") if k.strip()]
    keywords = []
    for kw in raw_keywords:
        kw_val = kw.get("name", "") if isinstance(kw, dict) else str(kw).strip()
        if kw_val:
            keywords.append({
                "keywordValue": {
                    "typeName": "keywordValue",
                    "multiple": False,
                    "typeClass": "primitive",
                    "value": kw_val,
                }
            })

    fields: List[Dict[str, Any]] = [
        {
            "typeName": "title",
            "multiple": False,
            "typeClass": "primitive",
            "value": str(title),
        },
        {
            "typeName": "author",
            "multiple": True,
            "typeClass": "compound",
            "value": authors,
        },
        {
            "typeName": "datasetContact",
            "multiple": True,
            "typeClass": "compound",
            "value": [
                {
                    "datasetContactEmail": {
                        "typeName": "datasetContactEmail",
                        "multiple": False,
                        "typeClass": "primitive",
                        "value": contact_email,
                    }
                }
            ],
        },
        {
            "typeName": "dsDescription",
            "multiple": True,
            "typeClass": "compound",
            "value": [
                {
                    "dsDescriptionValue": {
                        "typeName": "dsDescriptionValue",
                        "multiple": False,
                        "typeClass": "primitive",
                        "value": str(description),
                    }
                }
            ],
        },
        {
            "typeName": "subject",
            "multiple": True,
            "typeClass": "controlledVocabulary",
            "value": [default_subject],
        },
    ]

    if keywords:
        fields.append({
            "typeName": "keyword",
            "multiple": True,
            "typeClass": "compound",
            "value": keywords,
        })

    # Add public source URL as notesText for provenance
    source_url = f"{pub_base}/vault/doc/{clean_id}"
    fields.append({
        "typeName": "notesText",
        "multiple": False,
        "typeClass": "primitive",
        "value": f"Imported from Semantic Croissant: {source_url}",
    })

    return {
        "datasetVersion": {
            "metadataBlocks": {
                "citation": {
                    "displayName": "Citation Metadata",
                    "fields": fields,
                }
            }
        }
    }


class DataverseClient:
    """Minimal Dataverse Native API client."""

    def __init__(self, base_url: str, api_token: str, timeout: int = 60):
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token
        self.timeout = timeout
        self.headers = {"X-Dataverse-key": self.api_token}

    def collection_exists(self, alias: str) -> bool:
        resp = requests.get(
            f"{self.base_url}/api/dataverses/{alias}",
            headers=self.headers,
            timeout=self.timeout,
        )
        return resp.status_code == 200

    def get_collection_parent_alias(self, alias: str) -> Optional[str]:
        """Return the parent alias of an existing Dataverse collection, or None if not found."""
        resp = requests.get(
            f"{self.base_url}/api/dataverses/{alias}",
            headers=self.headers,
            timeout=self.timeout,
        )
        if resp.status_code != 200:
            return None
        data = resp.json().get("data") or {}
        # Dataverse returns ownerId; check parent's contents to confirm membership
        return data.get("alias")

    def resolve_alias_for_parent(self, desired_alias: str, parent_alias: str) -> Tuple[str, bool]:
        """Return (alias, exists_under_parent).

        Dataverse aliases are globally unique across the entire server.
        If desired_alias already exists under a DIFFERENT parent, scope it as
        '{parent_alias}-{desired_alias}'.
        """
        # Check if desired_alias is already a direct child of parent_alias
        resp = requests.get(
            f"{self.base_url}/api/dataverses/{parent_alias}/contents",
            headers=self.headers,
            timeout=self.timeout,
        )
        child_ids = set()
        if resp.status_code == 200:
            for entry in resp.json().get("data") or []:
                if entry.get("type") == "dataverse":
                    child_ids.add(entry.get("id"))

        def _is_child_of_parent(alias_to_check: str) -> Tuple[bool, bool]:
            """Returns (exists_globally, is_child_of_parent)."""
            r = requests.get(
                f"{self.base_url}/api/dataverses/{alias_to_check}",
                headers=self.headers,
                timeout=self.timeout,
            )
            if r.status_code != 200:
                return False, False
            dv_id = (r.json().get("data") or {}).get("id")
            return True, (dv_id in child_ids)

        exists_globally, is_child = _is_child_of_parent(desired_alias)
        if is_child:
            return desired_alias, True
        if not exists_globally:
            return desired_alias, False

        # desired_alias is taken by another parent; use parent-scoped alias
        scoped = slugify_alias(f"{parent_alias}-{desired_alias}", max_len=50)
        scoped_exists, scoped_is_child = _is_child_of_parent(scoped)
        return scoped, scoped_is_child

    def create_collection(
        self,
        parent_alias: str,
        name: str,
        alias: str,
        description: str = "",
        contact_email: str = "info@codata.org",
        affiliation: str = "ClimateAdapt4EOSC",
        dataverse_type: str = "RESEARCH_PROJECTS",
    ) -> Dict[str, Any]:
        payload = {
            "name": name,
            "alias": alias,
            "dataverseContacts": [{"contactEmail": contact_email}],
            "affiliation": affiliation,
            "description": description or name,
            "dataverseType": dataverse_type,
        }
        resp = requests.post(
            f"{self.base_url}/api/dataverses/{parent_alias}",
            headers={**self.headers, "Content-Type": "application/json"},
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def publish_collection(self, alias: str) -> Dict[str, Any]:
        resp = requests.post(
            f"{self.base_url}/api/dataverses/{alias}/actions/:publish",
            headers=self.headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def create_dataset(self, collection_alias: str, metadata: Dict[str, Any]) -> str:
        resp = requests.post(
            f"{self.base_url}/api/dataverses/{collection_alias}/datasets",
            headers={**self.headers, "Content-Type": "application/json"},
            json=metadata,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["data"]["persistentId"]

    def upload_file_bytes(
        self,
        persistent_id: str,
        filename: str,
        content: bytes,
        description: str = "",
        categories: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        json_data: Dict[str, Any] = {}
        if description:
            json_data["description"] = description
        if categories:
            json_data["categories"] = categories

        files = {"file": (filename, io.BytesIO(content))}
        data = {"jsonData": json.dumps(json_data)} if json_data else {}

        resp = requests.post(
            f"{self.base_url}/api/datasets/:persistentId/add",
            params={"persistentId": persistent_id},
            headers=self.headers,
            files=files,
            data=data,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def get_existing_datasets(self, collection_alias: str) -> List[Dict[str, Any]]:
        """List existing datasets (draft & published) in a Dataverse collection."""
        resp = requests.get(
            f"{self.base_url}/api/dataverses/{collection_alias}/contents",
            headers=self.headers,
            timeout=self.timeout,
        )
        if resp.status_code != 200:
            return []

        contents = resp.json().get("data") or []
        datasets: List[Dict[str, Any]] = []
        for entry in contents:
            if entry.get("type") != "dataset":
                continue
            protocol = entry.get("protocol", "")
            authority = entry.get("authority", "")
            identifier = entry.get("identifier", "")
            if not (protocol and authority and identifier):
                continue
            pid = f"{protocol}:{authority}/{identifier}"

            title = ""
            notes = ""
            version_state = ""
            filenames: List[str] = []
            try:
                vresp = requests.get(
                    f"{self.base_url}/api/datasets/:persistentId/versions/:latest",
                    params={"persistentId": pid},
                    headers=self.headers,
                    timeout=self.timeout,
                )
                if vresp.status_code == 200:
                    vdata = vresp.json().get("data") or {}
                    version_state = str(vdata.get("versionState") or "")
                    citation_fields = (
                        vdata.get("metadataBlocks", {})
                        .get("citation", {})
                        .get("fields", [])
                    )
                    for f in citation_fields:
                        tname = f.get("typeName")
                        if tname == "title":
                            title = str(f.get("value") or "")
                        elif tname == "notesText":
                            notes = str(f.get("value") or "")
                    for df in vdata.get("files") or []:
                        label = df.get("label") or df.get("dataFile", {}).get("filename") or ""
                        if label:
                            filenames.append(label)
            except requests.RequestException:
                pass

            datasets.append({
                "persistent_id": pid,
                "title": title,
                "notes": notes,
                "version_state": version_state,
                "filenames": filenames,
            })
        return datasets

    def wait_for_unlock(self, persistent_id: str, max_wait: int = 60, interval: float = 2.0) -> bool:
        """Wait for Dataverse dataset locks (e.g. tabular Ingest lock) to clear before publishing."""
        deadline = time.time() + max_wait
        while time.time() < deadline:
            try:
                resp = requests.get(
                    f"{self.base_url}/api/datasets/:persistentId/locks",
                    params={"persistentId": persistent_id},
                    headers=self.headers,
                    timeout=self.timeout,
                )
                if resp.status_code == 200:
                    locks = resp.json().get("data") or []
                    if not locks:
                        return True
            except requests.RequestException:
                pass
            time.sleep(interval)
        return False

    def publish_dataset(self, persistent_id: str, release_type: str = "major") -> Dict[str, Any]:
        self.wait_for_unlock(persistent_id)
        resp = requests.post(
            f"{self.base_url}/api/datasets/:persistentId/actions/:publish",
            params={"persistentId": persistent_id, "type": release_type},
            headers=self.headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()


def sync_collection_to_dataverse(
    client: DataverseClient,
    base_url: str,
    collection: Dict[str, Any],
    parent_alias: str,
    contact_email: str,
    affiliation: str,
    custom_alias: Optional[str] = None,
    recursive: bool = False,
    publish_collections: bool = False,
    publish_datasets: bool = False,
    dry_run: bool = False,
    public_base_url: Optional[str] = None,
) -> None:
    """Create a Dataverse collection and upload all datasets from a Semantic Croissant collection."""
    col_id = collection["id"]
    col_name = collection.get("name") or col_id
    col_desc = collection.get("description") or ""
    desired_alias = custom_alias or slugify_alias(col_name, fallback=f"col-{col_id[:8]}")
    alias = desired_alias
    collection_already_exists = False
    try:
        if client.api_token:
            alias, collection_already_exists = client.resolve_alias_for_parent(desired_alias, parent_alias)
    except requests.RequestException:
        collection_already_exists = False

    print(f"\n=== Collection: {col_name} ({col_id}) ===")
    print(f"    Dataverse alias: {alias} (parent: {parent_alias})")

    if dry_run:
        if collection_already_exists:
            print(f"    [DRY-RUN] Collection '{alias}' already exists under '{parent_alias}' — ignoring creation.")
        else:
            print(f"    [DRY-RUN] Would create Dataverse collection '{alias}' under '{parent_alias}'")
        if publish_collections:
            print(f"    [DRY-RUN] Would publish Dataverse collection '{alias}'")
    else:
        if collection_already_exists:
            print(f"    Collection '{alias}' already exists under '{parent_alias}' — ignoring creation.")
        else:
            client.create_collection(
                parent_alias=parent_alias,
                name=col_name,
                alias=alias,
                description=col_desc,
                contact_email=contact_email,
                affiliation=affiliation,
            )
            print(f"    Created Dataverse collection '{alias}' under '{parent_alias}'.")
        if publish_collections:
            try:
                client.publish_collection(alias)
                print(f"    Published Dataverse collection '{alias}'.")
            except requests.HTTPError as exc:
                msg = exc.response.text if exc.response is not None else str(exc)
                if "already been published" in msg.lower():
                    print(f"    Collection '{alias}' is already published.")
                else:
                    print(f"    Warning: Could not publish collection '{alias}': {exc} | {msg[:300]}")

    # Fetch existing datasets in this collection so we can ignore already-imported ones
    existing_datasets: List[Dict[str, Any]] = []
    if collection_already_exists and client.api_token:
        try:
            existing_datasets = client.get_existing_datasets(alias)
        except requests.RequestException:
            existing_datasets = []

    def find_existing_dataset(clean_item_id: str, ds_title: str) -> Optional[Dict[str, Any]]:
        target_jsonld = f"{clean_item_id}.jsonld"
        norm_title = str(ds_title).strip().lower()
        for ds in existing_datasets:
            if target_jsonld in ds.get("filenames", []):
                return ds
            if clean_item_id and clean_item_id in ds.get("notes", ""):
                return ds
            if norm_title and ds.get("title", "").strip().lower() == norm_title:
                return ds
        return None

    # Upload datasets in this collection
    items = collection.get("items") or []
    print(f"    Items to upload: {len(items)}")
    for item_id in items:
        croissant = fetch_croissant_item(base_url, item_id)
        if not croissant:
            print(f"    - Skipping '{item_id}': could not fetch Croissant JSON-LD")
            continue

        clean_id = item_id.removesuffix(".jsonld").removesuffix(".md")
        title = croissant.get("name") or item_id

        existing_ds = find_existing_dataset(clean_id, title)
        if existing_ds:
            existing_pid = existing_ds["persistent_id"]
            vstate = existing_ds.get("version_state", "")
            print(f"    - Ignoring '{title}' ({item_id}): already imported as {existing_pid} ({vstate or 'unknown'})")
            if publish_datasets and vstate != "RELEASED":
                if dry_run:
                    print(f"      [DRY-RUN] Would publish existing draft dataset {existing_pid}")
                else:
                    try:
                        client.publish_dataset(existing_pid, release_type="major")
                        existing_ds["version_state"] = "RELEASED"
                        print(f"      Published existing dataset {existing_pid}")
                    except requests.HTTPError as exc:
                        detail = exc.response.text[:300] if exc.response is not None else ""
                        print(f"      Warning: failed to publish dataset {existing_pid}: {exc} | {detail}")
            continue

        dv_meta = croissant_to_dataverse_metadata(
            croissant=croissant,
            item_id=item_id,
            base_url=base_url,
            contact_email=contact_email,
            public_base_url=public_base_url,
        )

        # Collect distribution files to upload
        dist_entries = croissant.get("distribution") or []
        if isinstance(dist_entries, dict):
            dist_entries = [dist_entries]

        if dry_run:
            print(f"    - [DRY-RUN] Would create dataset: '{title}' ({item_id}) + {len(dist_entries) + 1} file(s)")
            continue

        try:
            pid = client.create_dataset(alias, dv_meta)
            print(f"    - Created dataset '{title}' -> {pid}")
            existing_datasets.append({
                "persistent_id": pid,
                "title": str(title),
                "notes": clean_id,
                "filenames": [f"{clean_id}.jsonld"],
            })
        except requests.HTTPError as exc:
            print(f"    - Error creating dataset '{item_id}': {exc}")
            if exc.response is not None:
                print(f"      Response: {exc.response.text[:300]}")
            continue

        # 1. Upload Croissant JSON-LD metadata file
        try:
            client.upload_file_bytes(
                persistent_id=pid,
                filename=f"{clean_id}.jsonld",
                content=json.dumps(croissant, indent=2).encode("utf-8"),
                description="MLCommons Croissant JSON-LD metadata",
                categories=["Metadata"],
            )
            print(f"      Uploaded {clean_id}.jsonld")
        except requests.HTTPError as exc:
            print(f"      Warning: failed to upload {clean_id}.jsonld: {exc}")

        # 2. Upload distribution files + CDIF 1.1 JSON-LD for every file
        for dist in dist_entries:
            if not isinstance(dist, dict):
                continue
            content_url = normalize_vault_url(dist.get("contentUrl") or dist.get("url") or "", base_url)
            if not content_url or content_url.endswith(".jsonld"):
                continue
            fname = dist.get("name") or os.path.basename(urlparse(content_url).path) or f"{clean_id}.bin"
            try:
                fresp = requests.get(content_url, timeout=60)
                if fresp.status_code == 200 and fresp.content:
                    client.upload_file_bytes(
                        persistent_id=pid,
                        filename=fname,
                        content=fresp.content,
                        description=dist.get("description") or "",
                        categories=["Data"],
                    )
                    print(f"      Uploaded {fname} ({len(fresp.content)} bytes)")
                else:
                    print(f"      Skipping {fname}: HTTP {fresp.status_code}")
            except Exception as exc:
                print(f"      Warning: failed to fetch/upload {fname} from {content_url}: {exc}")

            # Produce & upload CDIF 1.1 JSON-LD for this file
            cdif_fname = f"{Path(fname).stem}.cdif.jsonld"
            try:
                cdif_doc = build_file_cdif_1_1(
                    croissant=croissant,
                    dist=dist,
                    fname=fname,
                    base_url=base_url,
                    public_base_url=public_base_url,
                    item_id=clean_id,
                )
                client.upload_file_bytes(
                    persistent_id=pid,
                    filename=cdif_fname,
                    content=json.dumps(cdif_doc, indent=2).encode("utf-8"),
                    description=f"CDIF 1.1 variables metadata for {fname}",
                    categories=["Metadata", "CDIF 1.1"],
                )
                print(f"      Uploaded {cdif_fname} (CDIF 1.1)")
            except Exception as exc:
                print(f"      Warning: failed to upload {cdif_fname}: {exc}")

        if publish_datasets:
            try:
                client.publish_dataset(pid, release_type="major")
                print(f"      Published dataset {pid}")
            except requests.HTTPError as exc:
                detail = exc.response.text[:300] if exc.response is not None else ""
                print(f"      Warning: failed to publish dataset {pid}: {exc} | {detail}")

    # Optionally recurse into child subcollections
    if recursive:
        children = fetch_child_collections(base_url, col_id)
        for child in children:
            sync_collection_to_dataverse(
                client=client,
                base_url=base_url,
                collection=child,
                parent_alias=alias,
                contact_email=contact_email,
                affiliation=affiliation,
                custom_alias=None,
                recursive=True,
                publish_collections=publish_collections,
                publish_datasets=publish_datasets,
                dry_run=dry_run,
                public_base_url=public_base_url,
            )


def diff_collection_with_dataverse(
    client: DataverseClient,
    base_url: str,
    collection: Dict[str, Any],
    parent_alias: str = "root",
    custom_alias: Optional[str] = None,
    recursive: bool = True,
) -> Dict[str, Any]:
    """Compare a Semantic Croissant collection (and optionally subcollections) with Dataverse."""
    report_collections: List[Dict[str, Any]] = []

    def _walk(col: Dict[str, Any], p_alias: str, c_alias: Optional[str] = None) -> None:
        col_id = col["id"]
        col_name = col.get("name") or col_id
        desired_alias = c_alias or slugify_alias(col_name, fallback=f"col-{col_id[:8]}")

        alias = desired_alias
        exists = False
        existing_datasets: List[Dict[str, Any]] = []
        try:
            alias, exists = client.resolve_alias_for_parent(desired_alias, p_alias)
            if exists:
                existing_datasets = client.get_existing_datasets(alias)
        except requests.RequestException:
            pass

        matched_pids = set()
        new_datasets: List[Dict[str, Any]] = []
        draft_datasets: List[Dict[str, Any]] = []
        synced_datasets: List[Dict[str, Any]] = []

        for item_id in col.get("items") or []:
            croissant = fetch_croissant_item(base_url, item_id)
            if not croissant:
                continue
            clean_id = item_id.removesuffix(".jsonld").removesuffix(".md")
            title = str(croissant.get("name") or item_id)
            dist_entries = croissant.get("distribution") or []
            if isinstance(dist_entries, dict):
                dist_entries = [dist_entries]

            target_jsonld = f"{clean_id}.jsonld"
            norm_title = title.strip().lower()
            found = None
            for ds in existing_datasets:
                if target_jsonld in ds.get("filenames", []):
                    found = ds
                    break
                if clean_id and clean_id in ds.get("notes", ""):
                    found = ds
                    break
                if norm_title and ds.get("title", "").strip().lower() == norm_title:
                    found = ds
                    break

            if not found:
                new_datasets.append({
                    "item_id": item_id,
                    "title": title,
                    "files_count": len(dist_entries) + 1,
                })
            else:
                pid = found["persistent_id"]
                matched_pids.add(pid)
                vstate = found.get("version_state", "")
                if vstate != "RELEASED":
                    draft_datasets.append({
                        "item_id": item_id,
                        "title": title,
                        "persistent_id": pid,
                        "version_state": vstate or "DRAFT",
                    })
                else:
                    synced_datasets.append({
                        "item_id": item_id,
                        "title": title,
                        "persistent_id": pid,
                    })

        dv_only = [
            {
                "title": ds.get("title") or ds["persistent_id"],
                "persistent_id": ds["persistent_id"],
                "version_state": ds.get("version_state", ""),
            }
            for ds in existing_datasets
            if ds["persistent_id"] not in matched_pids
        ]

        report_collections.append({
            "id": col_id,
            "name": col_name,
            "alias": alias,
            "parent_alias": p_alias,
            "exists_in_dataverse": exists,
            "dataverse_url": f"{client.base_url}/dataverse/{alias}",
            "new_datasets": new_datasets,
            "draft_datasets": draft_datasets,
            "synced_datasets": synced_datasets,
            "dataverse_only_datasets": dv_only,
        })

        if recursive:
            try:
                children = fetch_child_collections(base_url, col_id)
            except requests.RequestException:
                children = []
            for child in children:
                _walk(child, alias, None)

    _walk(collection, parent_alias, custom_alias)

    summary = {
        "collections_to_create": sum(1 for c in report_collections if not c["exists_in_dataverse"]),
        "datasets_to_upload": sum(len(c["new_datasets"]) for c in report_collections),
        "drafts_to_publish": sum(len(c["draft_datasets"]) for c in report_collections),
        "already_synced": sum(len(c["synced_datasets"]) for c in report_collections),
        "dataverse_only": sum(len(c["dataverse_only_datasets"]) for c in report_collections),
    }

    return {
        "dataverse_url": client.base_url,
        "collections": report_collections,
        "summary": summary,
    }


def publish_single_dataset_to_dataverse(
    client: DataverseClient,
    base_url: str,
    item_id: str,
    target_alias: str = "root",
    contact_email: str = "info@codata.org",
    publish: bool = True,
    public_base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Upload and publish a single Semantic Croissant Vault dataset to a Dataverse collection."""
    clean_id = item_id.removesuffix(".jsonld").removesuffix(".md")
    croissant = fetch_croissant_item(base_url, clean_id)
    if not croissant:
        raise ValueError(f"Could not fetch Croissant JSON-LD for '{clean_id}'")

    title = str(croissant.get("name") or clean_id)

    # Check if already imported in target_alias
    existing_datasets = client.get_existing_datasets(target_alias)
    target_jsonld = f"{clean_id}.jsonld"
    norm_title = title.strip().lower()
    existing_ds = None
    for ds in existing_datasets:
        if target_jsonld in ds.get("filenames", []) or (clean_id and clean_id in ds.get("notes", "")) or (norm_title and ds.get("title", "").strip().lower() == norm_title):
            existing_ds = ds
            break

    uploaded_files: List[str] = []
    warnings: List[str] = []

    dist_entries = croissant.get("distribution") or []
    if isinstance(dist_entries, dict):
        dist_entries = [dist_entries]

    if existing_ds:
        pid = existing_ds["persistent_id"]
        already_existed = True
        vstate = existing_ds.get("version_state", "")
        existing_files = set(existing_ds.get("filenames") or [])
        added_cdif = False
        # Ensure CDIF 1.1 JSON-LD exists for every file in distribution
        for dist in dist_entries:
            if not isinstance(dist, dict):
                continue
            content_url = normalize_vault_url(dist.get("contentUrl") or dist.get("url") or "", base_url)
            if not content_url or content_url.endswith(".jsonld"):
                continue
            fname = dist.get("name") or os.path.basename(urlparse(content_url).path) or f"{clean_id}.bin"
            cdif_fname = f"{Path(fname).stem}.cdif.jsonld"
            if cdif_fname in existing_files:
                continue
            try:
                cdif_doc = build_file_cdif_1_1(
                    croissant=croissant,
                    dist=dist,
                    fname=fname,
                    base_url=base_url,
                    public_base_url=public_base_url,
                    item_id=clean_id,
                )
                client.upload_file_bytes(
                    persistent_id=pid,
                    filename=cdif_fname,
                    content=json.dumps(cdif_doc, indent=2).encode("utf-8"),
                    description=f"CDIF 1.1 variables metadata for {fname}",
                    categories=["Metadata", "CDIF 1.1"],
                )
                uploaded_files.append(cdif_fname)
                added_cdif = True
            except Exception as exc:
                warnings.append(f"Failed to upload {cdif_fname}: {exc}")

        if publish and (vstate != "RELEASED" or added_cdif):
            try:
                client.publish_dataset(pid, release_type="minor" if (vstate == "RELEASED" and added_cdif) else "major")
                vstate = "RELEASED"
            except requests.HTTPError as exc:
                detail = exc.response.text[:300] if exc.response is not None else ""
                warnings.append(f"Failed to publish existing dataset {pid}: {exc} | {detail}")
    else:
        already_existed = False
        dv_meta = croissant_to_dataverse_metadata(
            croissant=croissant,
            item_id=clean_id,
            base_url=base_url,
            contact_email=contact_email,
            public_base_url=public_base_url,
        )
        pid = client.create_dataset(target_alias, dv_meta)
        vstate = "DRAFT"

        # 1. Upload Croissant JSON-LD metadata
        try:
            client.upload_file_bytes(
                persistent_id=pid,
                filename=f"{clean_id}.jsonld",
                content=json.dumps(croissant, indent=2).encode("utf-8"),
                description="MLCommons Croissant JSON-LD metadata",
                categories=["Metadata"],
            )
            uploaded_files.append(f"{clean_id}.jsonld")
        except requests.HTTPError as exc:
            warnings.append(f"Failed to upload {clean_id}.jsonld: {exc}")

        # 2. Upload distribution files + CDIF 1.1 JSON-LD for every file
        for dist in dist_entries:
            if not isinstance(dist, dict):
                continue
            content_url = normalize_vault_url(dist.get("contentUrl") or dist.get("url") or "", base_url)
            if not content_url or content_url.endswith(".jsonld"):
                continue
            fname = dist.get("name") or os.path.basename(urlparse(content_url).path) or f"{clean_id}.bin"
            try:
                fresp = requests.get(content_url, timeout=60)
                if fresp.status_code == 200 and fresp.content:
                    client.upload_file_bytes(
                        persistent_id=pid,
                        filename=fname,
                        content=fresp.content,
                        description=dist.get("description") or "",
                        categories=["Data"],
                    )
                    uploaded_files.append(fname)
                else:
                    warnings.append(f"Skipped {fname}: HTTP {fresp.status_code}")
            except Exception as exc:
                warnings.append(f"Failed to fetch/upload {fname}: {exc}")

            cdif_fname = f"{Path(fname).stem}.cdif.jsonld"
            try:
                cdif_doc = build_file_cdif_1_1(
                    croissant=croissant,
                    dist=dist,
                    fname=fname,
                    base_url=base_url,
                    public_base_url=public_base_url,
                    item_id=clean_id,
                )
                client.upload_file_bytes(
                    persistent_id=pid,
                    filename=cdif_fname,
                    content=json.dumps(cdif_doc, indent=2).encode("utf-8"),
                    description=f"CDIF 1.1 variables metadata for {fname}",
                    categories=["Metadata", "CDIF 1.1"],
                )
                uploaded_files.append(cdif_fname)
            except Exception as exc:
                warnings.append(f"Failed to upload {cdif_fname}: {exc}")

        if publish:
            try:
                client.publish_dataset(pid, release_type="major")
                vstate = "RELEASED"
            except requests.HTTPError as exc:
                detail = exc.response.text[:300] if exc.response is not None else ""
                warnings.append(f"Failed to publish dataset {pid}: {exc} | {detail}")

    return {
        "status": "success",
        "item_id": clean_id,
        "title": title,
        "persistent_id": pid,
        "dataset_url": f"{client.base_url}/dataset.xhtml?persistentId={pid}",
        "collection_alias": target_alias,
        "collection_url": f"{client.base_url}/dataverse/{target_alias}",
        "already_existed": already_existed,
        "version_state": vstate,
        "uploaded_files": uploaded_files,
        "warnings": warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create Dataverse collection(s) and upload datasets from a Semantic Croissant collection URL."
    )
    parser.add_argument(
        "collection_url",
        help="Semantic Croissant collection URL (e.g. https://ai.climate-adapt4eosc.eu/collections/f5bdc606-7afb-4bff-a0f9-70f75fadd7ff)",
    )
    parser.add_argument("--config", help="Path to config file (defaults to profiles/default.env or default.conf)")
    parser.add_argument("--dataverse", help="Override DATAVERSE server URL")
    parser.add_argument("--token", help="Override DATAVERSE_TOKEN API key")
    parser.add_argument("--parent", default="root", help="Parent Dataverse collection alias (default: root)")
    parser.add_argument("--alias", help="Custom alias for the created Dataverse collection")
    parser.add_argument("--contact-email", default="info@codata.org", help="Contact email for collection/datasets")
    parser.add_argument("--affiliation", default="ClimateAdapt4EOSC", help="Affiliation for the created collection")
    parser.add_argument("--recursive", action="store_true", help="Also create subcollections and upload their datasets")
    parser.add_argument("--publish", action="store_true", help="Publish both collections and datasets (new and existing drafts)")
    parser.add_argument("--publish-collections", action="store_true", help="Publish Dataverse collections only")
    parser.add_argument("--publish-datasets", action="store_true", help="Publish Dataverse datasets only")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without modifying Dataverse")

    args = parser.parse_args()

    cfg = load_config(args.config)
    dv_url = args.dataverse or cfg.get("DATAVERSE")
    dv_token = args.token or cfg.get("DATAVERSE_TOKEN")

    if not dv_url:
        print("Error: DATAVERSE is not set in config or --dataverse.", file=sys.stderr)
        return 1
    if not dv_token and not args.dry_run:
        print("Error: DATAVERSE_TOKEN is not set in config or --token.", file=sys.stderr)
        return 1

    dv_url, parsed_parent = parse_dataverse_url(dv_url, default_parent=args.parent)
    parent_alias = parsed_parent if args.parent == "root" else args.parent

    print(f"Dataverse server: {dv_url} (parent: {parent_alias})")
    base_url, collection_id = parse_collection_url(args.collection_url)
    collection = fetch_collection(base_url, collection_id)

    client = DataverseClient(dv_url, dv_token or "")
    sync_collection_to_dataverse(
        client=client,
        base_url=base_url,
        collection=collection,
        parent_alias=parent_alias,
        contact_email=args.contact_email,
        affiliation=args.affiliation,
        custom_alias=args.alias,
        recursive=args.recursive,
        publish_collections=args.publish or args.publish_collections,
        publish_datasets=args.publish or args.publish_datasets,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
