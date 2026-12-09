from fastapi import FastAPI, Request, BackgroundTasks
from pydantic import BaseModel
from typing import Optional
class GenericProcessRequest(BaseModel):
    url: Optional[str] = None
    vision: bool = False
import os
import time
import subprocess
import shutil
import urllib.request
import urllib.parse
import json
from rdflib import Graph
app = FastAPI(title="Semantic Croissant API")

from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)

from fastapi.staticfiles import StaticFiles
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import FileResponse, HTMLResponse
import secrets
import os

if os.path.exists("/app/static"):
    app.mount("/static", StaticFiles(directory="/app/static"), name="static")
elif os.path.exists("api/static"):
    app.mount("/static", StaticFiles(directory="api/static"), name="static")

# Protected /dumps file distribution
DUMPS_DIR = "/app/dumps" if os.path.exists("/app/dumps") else os.path.abspath("dumps")
DUMPS_USER = os.environ.get("DUMPS_USER", "admin")
DUMPS_PASSWORD = os.environ.get("DUMPS_PASSWORD", "croissant2026")
security = HTTPBasic()

def authenticate_dumps_user(credentials: HTTPBasicCredentials = Depends(security)):
    is_correct_username = secrets.compare_digest(credentials.username.encode("utf-8"), DUMPS_USER.encode("utf-8"))
    is_correct_password = secrets.compare_digest(credentials.password.encode("utf-8"), DUMPS_PASSWORD.encode("utf-8"))
    if not (is_correct_username and is_correct_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username

@app.api_route("/dumps/{filepath:path}", methods=["GET", "HEAD"])
async def get_dump_file(filepath: str, request: Request, user: str = Depends(authenticate_dumps_user)):
    """Serves protected dump files or an HTML directory listing with Basic Auth."""
    full_path = os.path.abspath(os.path.join(DUMPS_DIR, filepath)) if filepath else DUMPS_DIR
    
    # Path traversal protection
    if not full_path.startswith(os.path.abspath(DUMPS_DIR)):
        raise HTTPException(status_code=403, detail="Access denied")

    if not os.path.exists(full_path):
        raise HTTPException(status_code=404, detail="File or directory not found")

    if os.path.isdir(full_path):
        entries = sorted(os.listdir(full_path))
        html_lines = [
            "<!DOCTYPE html>",
            "<html><head><meta charset='utf-8'><title>Semantic Croissant Protected Dumps</title>",
            "<style>body{font-family:sans-serif;margin:40px;background:#f8fafc;color:#1e293b}a{color:#2563eb;text-decoration:none}a:hover{text-decoration:underline}table{width:100%;max-width:900px;border-collapse:collapse;margin-top:20px}th,td{padding:10px 14px;border-bottom:1px solid #e2e8f0;text-align:left}th{background:#e2e8f0}</style>",
            "</head><body>",
            f"<h2>Index of /dumps/{filepath}</h2>",
            "<p>Authenticated as: <b>" + str(user) + "</b></p>",
            "<table><tr><th>Name</th><th>Size</th><th>Last Modified</th></tr>"
        ]
        if filepath:
            parent = "/".join(filepath.rstrip("/").split("/")[:-1])
            html_lines.append(f"<tr><td><a href='/dumps/{parent}'>📁 .. (parent directory)</a></td><td>-</td><td>-</td></tr>")
        
        for e in entries:
            e_path = os.path.join(full_path, e)
            e_rel = os.path.join(filepath, e).lstrip("/")
            is_dir = os.path.isdir(e_path)
            size_str = "-"
            if not is_dir:
                try:
                    size_b = os.path.getsize(e_path)
                    if size_b >= 1024 * 1024 * 1024:
                        size_str = f"{size_b / (1024**3):.2f} GB"
                    elif size_b >= 1024 * 1024:
                        size_str = f"{size_b / (1024**2):.2f} MB"
                    elif size_b >= 1024:
                        size_str = f"{size_b / 1024:.2f} KB"
                    else:
                        size_str = f"{size_b} B"
                except OSError:
                    pass
            try:
                mtime_str = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(e_path)))
            except OSError:
                mtime_str = "-"
            icon = "📁 " if is_dir else "📄 "
            html_lines.append(f"<tr><td><a href='/dumps/{e_rel}'>{icon}{e}</a></td><td>{size_str}</td><td>{mtime_str}</td></tr>")
        html_lines.append("</table></body></html>")
        return HTMLResponse(content="\n".join(html_lines))

    # Support HTTP Range requests for resuming large downloads
    file_size = os.path.getsize(full_path)
    range_header = request.headers.get("range")
    if range_header and range_header.startswith("bytes="):
        try:
            byte_range = range_header[6:].strip()
            parts = byte_range.split("-")
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
            if start >= file_size or end >= file_size or start > end:
                raise HTTPException(status_code=416, detail="Range Not Satisfiable")
            content_length = end - start + 1

            def iterfile():
                with open(full_path, "rb") as f:
                    f.seek(start)
                    remaining = content_length
                    chunk_sz = 1048576  # 1MB
                    while remaining > 0:
                        read_bytes = min(remaining, chunk_sz)
                        data = f.read(read_bytes)
                        if not data:
                            break
                        remaining -= len(data)
                        yield data

            headers = {
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(content_length),
                "Content-Disposition": f'attachment; filename="{os.path.basename(full_path)}"'
            }
            from starlette.responses import StreamingResponse
            return StreamingResponse(iterfile(), status_code=206, headers=headers, media_type="application/octet-stream")
        except HTTPException:
            raise
        except Exception:
            pass

    response = FileResponse(path=full_path, filename=os.path.basename(full_path))
    response.headers["Accept-Ranges"] = "bytes"
    return response

@app.api_route("/dumps", methods=["GET", "HEAD"])
async def get_dumps_root(request: Request, user: str = Depends(authenticate_dumps_user)):
    return await get_dump_file("", request=request, user=user)



DATA_DIR = "/data"
INDEX_DIR = "/volumes/server"
DATA_FILE = os.path.join(DATA_DIR, "data.nt")
QLEVER_FILE = os.path.join(INDEX_DIR, "Qleverfile")
QLEVER_URL = os.environ.get("QLEVER_URL", "http://server:7011").rstrip("/")
PROFILE_NAME = os.environ.get("PROFILE_NAME", "default")

def generate_qleverfile():
    content = f"""[data]
NAME = croissant
GET_DATA_CMD = cat data.nt > croissant.nt
INDEX_INPUT_FILES = croissant.nt

[server]
PORT = 7011
ACCESS_TOKEN = croissant_7643543846_Zs6nw7yi3Z9m
HOST_NAME = {PROFILE_NAME}-server

[runtime]
SERVER_CONTAINER = {PROFILE_NAME}-server
SYSTEM = native
"""
    with open(QLEVER_FILE, "w") as f:
        f.write(content)

def rebuild_index():
    if not os.path.exists(QLEVER_FILE):
        generate_qleverfile()
    
    # Copy data.nt to INDEX_DIR so qlever-index container can see it
    shutil.copy(DATA_FILE, os.path.join(INDEX_DIR, "data.nt"))
    
    print("Starting QLever index rebuild...", flush=True)
    try:
        # 1. Delete existing index files
        for f in os.listdir(INDEX_DIR):
            if f.startswith("croissant."):
                os.remove(os.path.join(INDEX_DIR, f))
        
        # 2. Restart QLever Server
        subprocess.run(
            ["docker", "restart", f"{PROFILE_NAME}-server"],
            check=True
        )
        print("Index rebuild completed and server restarted.", flush=True)
    except Exception as e:
        print(f"Error rebuilding index: {e}", flush=True)

import urllib.parse

def sanitize_jsonld_ids(obj):
    if isinstance(obj, dict):
        if "@id" in obj and isinstance(obj["@id"], str):
            obj["@id"] = urllib.parse.quote(obj["@id"], safe=':/#?=&')
        for k, v in obj.items():
            sanitize_jsonld_ids(v)
    elif isinstance(obj, list):
        for item in obj:
            sanitize_jsonld_ids(item)

@app.post("/add_record")
async def add_record(request: Request, background_tasks: BackgroundTasks, rebuild: bool = False):
    payload = await request.body()
    
    # 1. Convert JSON-LD to NTriples
    try:
        data = json.loads(payload)
        sanitize_jsonld_ids(data)
        
        # Inject cr:Dataset type to differentiate live records
        if "@type" in data:
            if isinstance(data["@type"], list):
                if "cr:Dataset" not in data["@type"] and "http://mlcommons.org/croissant/Dataset" not in data["@type"]:
                    data["@type"].append("http://mlcommons.org/croissant/Dataset")
            elif isinstance(data["@type"], str):
                data["@type"] = [data["@type"], "http://mlcommons.org/croissant/Dataset"]
        else:
            data["@type"] = "http://mlcommons.org/croissant/Dataset"
            
        g = Graph()
        g.parse(data=json.dumps(data), format='json-ld')
        nt_data = g.serialize(format='nt')
    except Exception as e:
        return {"error": f"Failed to parse JSON-LD: {str(e)}"}, 400

    # 2. Append to data.nt for persistence
    try:
        with open(DATA_FILE, "a") as f:
            f.write(nt_data)
            # Add a newline just in case
            if not nt_data.endswith("\n"):
                f.write("\n")
    except Exception as e:
        return {"error": f"Failed to write to {DATA_FILE}: {str(e)}"}, 500

    # 3. Live INSERT DATA to QLever
    try:
        access_token = os.environ.get("QLEVER_SERVER_ACCESS_TOKEN", "croissant_7643543846_Zs6nw7yi3Z9m")
        # Ensure we only send valid triples. Empty payload causes parse error.
        if nt_data.strip():
            insert_query = f"INSERT DATA {{ {nt_data} }}".encode("utf-8")
            req = urllib.request.Request(
                f"{QLEVER_URL}/", 
                data=insert_query,
                headers={
                    "Content-type": "application/sparql-update",
                    "Authorization": f"Bearer {access_token}"
                }
            )
            with urllib.request.urlopen(req) as response:
                result = response.read().decode()
                print(f"Live insertion result: {result}", flush=True)
    except Exception as e:
        print(f"Failed to inject triples into live QLever instance: {e}", flush=True)
        # Even if live insertion fails, the data is saved in data.nt, so a rebuild would pick it up

    # 4. Trigger offline rebuild in background if requested
    if rebuild:
        background_tasks.add_task(rebuild_index)
        return {"status": "success", "message": "Record added instantly and full index rebuild scheduled."}
    
    return {"status": "success", "message": "Record added and injected instantly."}

@app.post("/rebuild")
async def trigger_rebuild(background_tasks: BackgroundTasks):
    background_tasks.add_task(rebuild_index)
    return {"status": "success", "message": "Index rebuild scheduled."}

import concurrent.futures

def search_datasets(q: str):
    q_lower = q.lower()
    terms = q_lower.split()
    
    dataset_sets = []
    
    for i, t in enumerate(terms):
        if len(t) <= 2:
            continue
        
        query = f"""
        PREFIX schema: <https://schema.org/>
        PREFIX schema_http: <http://schema.org/>
        PREFIX cr: <http://mlcommons.org/croissant/>
        SELECT DISTINCT ?dataset WHERE {{
          {{
            {{ ?dataset a schema:Dataset }} UNION {{ ?dataset a schema_http:Dataset }}
            ?dataset ?p ?val .
            FILTER(?p IN (schema:name, schema_http:name, schema:description, schema_http:description, schema:keywords, schema_http:keywords))
            FILTER(CONTAINS(?val, "{t}"))
          }}
          UNION
          {{
            ?dataset a cr:Dataset .
            ?dataset ?p_live ?val_live .
            FILTER(?p_live IN (schema:name, schema_http:name, schema:description, schema_http:description, schema:keywords, schema_http:keywords))
            FILTER(CONTAINS(LCASE(STR(?val_live)), "{t}"))
          }}
        }} LIMIT 5000
        """
        
        url = f"{QLEVER_URL}/"
        data = urllib.parse.urlencode({"query": query}).encode('ascii')
        req = urllib.request.Request(url, data=data, headers={"User-Agent": "curl/7.68.0"})
        try:
            with urllib.request.urlopen(req) as response:
                res_data = json.loads(response.read().decode())
                bindings = res_data.get("results", {}).get("bindings", [])
                dataset_ids = set(b["dataset"]["value"] for b in bindings)
                dataset_sets.append(dataset_ids)
        except Exception as e:
            print(f"Search dataset query failed for term '{t}': {e}")
            return []

    if not dataset_sets:
        return []
        
    final_datasets = list(set.intersection(*dataset_sets))
    return final_datasets

def get_datasets_properties(dataset_ids):
    if not dataset_ids:
        return []
        
    in_values = ", ".join([f'"_:{ds}"' if ds.startswith('bn') else f'"{ds}"' for ds in dataset_ids])
    
    sparql = f"""
    PREFIX schema: <https://schema.org/>
    PREFIX schema_http: <http://schema.org/>
    PREFIX cr: <http://mlcommons.org/croissant/>
    PREFIX sc: <https://schema.org/>
    SELECT DISTINCT ?dataset ?name ?description ?keyword ?url ?creator_name ?citation ?identifier WHERE {{
      {{ ?dataset a schema:Dataset }} UNION {{ ?dataset a schema_http:Dataset }} UNION {{ ?dataset a cr:Dataset }}
      FILTER(STR(?dataset) IN ({in_values}))
      
      OPTIONAL {{
        {{ ?dataset schema:name ?name }} UNION {{ ?dataset schema_http:name ?name }}
      }}
      OPTIONAL {{
        {{ ?dataset schema:description ?description }} UNION {{ ?dataset schema_http:description ?description }}
      }}
      OPTIONAL {{
        {{ ?dataset schema:keywords ?keyword }} UNION {{ ?dataset schema_http:keywords ?keyword }}
      }}
      OPTIONAL {{
        {{ ?dataset schema:url ?url }} UNION {{ ?dataset schema_http:url ?url }}
      }}
      OPTIONAL {{
        {{ ?dataset schema:creator ?creator_node }} UNION {{ ?dataset schema_http:creator ?creator_node }}
        {{ ?creator_node schema:name ?creator_name }} UNION {{ ?creator_node schema_http:name ?creator_name }}
      }}
      OPTIONAL {{
        ?dataset cr:citeAs ?citation
      }}
      OPTIONAL {{
        {{ ?dataset schema:identifier ?identifier }} UNION {{ ?dataset schema_http:identifier ?identifier }}
      }}
    }}
    """
    
    encoded = urllib.parse.urlencode({"query": sparql}).encode("utf-8")
    url = f"{QLEVER_URL}/"
    req = urllib.request.Request(
        url, 
        data=encoded,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded"
        }
    )
    try:
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read().decode()).get("results", {}).get("bindings", [])
    except Exception:
        return []

import httpx
from fastapi.responses import StreamingResponse


from fastapi.responses import FileResponse

@app.get("/dataverse")
async def view_dataverse():
    import os
    file_path = os.path.join(os.path.dirname(__file__), "static/dataverse_loading.html")
    if not os.path.exists(file_path):
        file_path = "api/static/dataverse_loading.html"
    from fastapi.responses import HTMLResponse
    return HTMLResponse(content=render_html_template(file_path, request=None))

@app.get("/add")
@app.get("/url")
async def view_add():
    import os
    file_path = os.path.join(os.path.dirname(__file__), "static/generic_loading.html")
    if not os.path.exists(file_path):
        file_path = "api/static/generic_loading.html"
    from fastapi.responses import HTMLResponse
    return HTMLResponse(content=render_html_template(file_path, request=None))

@app.get("/dspace")
async def process_dspace(url: str):
    import urllib.parse
    import xml.etree.ElementTree as ET
    import httpx
    
    parts = urllib.parse.urlparse(url)
    host = parts.netloc
    path = parts.path
    if '/handle/' not in path:
        return {"error": "Not a valid DSpace handle URL"}
        
    handle = path.split('/handle/')[-1]
    oai_url = f"https://{host}/dspace-oai/request?verb=GetRecord&metadataPrefix=datacite&identifier=oai:{host}:{handle}"
    
    async with httpx.AsyncClient() as client:
        res = await client.get(oai_url)
        if res.status_code != 200:
            return {"error": f"Failed to fetch OAI-PMH record: HTTP {res.status_code}"}
            
    try:
        root = ET.fromstring(res.content)
    except Exception as e:
        return {"error": f"Failed to parse XML: {str(e)}"}
        
    namespaces = {
        'oai': 'http://www.openarchives.org/OAI/2.0/',
        'datacite': 'http://datacite.org/schema/kernel-4'
    }
    
    record = root.find('.//oai:record/oai:metadata/datacite:resource', namespaces)
    if record is None:
        return {"error": "Datacite resource not found in OAI-PMH response"}
        
    title_node = record.find('.//datacite:title', namespaces)
    title = title_node.text if title_node is not None else ""
    
    pub_node = record.find('.//datacite:publisher', namespaces)
    publisher = pub_node.text if pub_node is not None else ""
    
    year_node = record.find('.//datacite:publicationYear', namespaces)
    pub_year = year_node.text if year_node is not None else ""
    
    creators = []
    for creator in record.findall('.//datacite:creator/datacite:creatorName', namespaces):
        if creator.text: creators.append({"@type": "Person", "name": creator.text})
        
    keywords = []
    for subj in record.findall('.//datacite:subject', namespaces):
        if subj.text: keywords.append(subj.text)
        
    desc = []
    for d in record.findall('.//datacite:description', namespaces):
        if d.text: desc.append(d.text)
        
    croissant = {
        "@context": {
            "@language": "en",
            "@vocab": "https://schema.org/",
            "citeAs": "cr:citeAs",
            "column": "cr:column",
            "conformsTo": "dct:conformsTo",
            "cr": "http://mlcommons.org/croissant/",
            "data": {"@id": "cr:data", "@type": "@json"},
            "dataType": {"@id": "cr:dataType", "@type": "@vocab"},
            "dct": "http://purl.org/dc/terms/",
            "extract": "cr:extract",
            "field": "cr:field",
            "fileProperty": "cr:fileProperty",
            "fileObject": "cr:fileObject",
            "fileSet": "cr:fileSet",
            "format": "cr:format",
            "includes": "cr:includes",
            "isLiveDataset": "cr:isLiveDataset",
            "jsonPath": "cr:jsonPath",
            "key": "cr:key",
            "md5": "cr:md5",
            "parentField": "cr:parentField",
            "path": "cr:path",
            "recordSet": "cr:recordSet",
            "references": "cr:references",
            "regex": "cr:regex",
            "repeated": "cr:repeated",
            "replace": "cr:replace",
            "sc": "https://schema.org/",
            "separator": "cr:separator",
            "source": "cr:source",
            "subField": "cr:subField",
            "transform": "cr:transform"
        },
        "@type": "sc:Dataset",
        "conformsTo": "http://mlcommons.org/croissant/1.0",
        "name": title,
        "description": "\n".join(desc),
        "url": url,
        "datePublished": pub_year,
        "publisher": {"@type": "Organization", "name": publisher} if publisher else None,
        "creator": creators,
        "keywords": keywords,
        "distribution": []
    }
    
    # Clean up empty values
    croissant = {k: v for k, v in croissant.items() if v}
    
    return croissant

@app.post("/api/generic/process")
async def process_generic(
    request: Request,
    url: str = None,
    vision: bool = False,
    host: str = None,
    engine: str = None,
    ollama_visual_model: str = None
):
    import asyncio
    import re
    from fastapi import HTTPException
    
    if not url:
        try:
            body = await request.json()
            if isinstance(body, dict):
                url = body.get("url") or url
                if "vision" in body:
                    vision = bool(body.get("vision"))
                if "host" in body:
                    host = body.get("host") or host
                if "engine" in body:
                    engine = body.get("engine") or engine
                if "ollama_visual_model" in body:
                    ollama_visual_model = body.get("ollama_visual_model") or ollama_visual_model
                elif "OLLAMA_VISUAL_MODEL" in body:
                    ollama_visual_model = body.get("OLLAMA_VISUAL_MODEL") or ollama_visual_model
        except Exception:
            pass
    if not url:
        raise HTTPException(status_code=400, detail="Missing required parameter url")
        
    import os
    # Resolve relative or test file paths if target exists on disk
    resolved_url = url
    if not url.startswith("http://") and not url.startswith("https://") and not os.path.exists(resolved_url):
        base_dirs = ["/app/palefire", "/mediaquantum/qlever/semantic-croissant/palefire", "/mediaquantum/qlever/semantic-croissant", "/app", os.getcwd()]
        for b in base_dirs:
            cand = os.path.join(b, url.lstrip("/"))
            if os.path.exists(cand):
                resolved_url = cand
                break

    # Determine host: explicit parameter > Host header > environment variable
    client_host = host
    # If client_host was passed with legacy or incorrect tld .ai, normalize to .eu unless explicitly configured
    if client_host:
        client_host = str(client_host).strip()
        if "ai.mediaquantum.ai" in client_host:
            client_host = client_host.replace("ai.mediaquantum.ai", "ai.mediaquantum.eu")
    if not client_host:
        client_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if not client_host:
        client_host = os.environ.get("HOST") or os.environ.get("MCP_DOMAIN") or "ai.mediaquantum.eu"
    if client_host and "ai.mediaquantum.ai" in str(client_host):
        client_host = str(client_host).replace("ai.mediaquantum.ai", "ai.mediaquantum.eu")

    script_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../convertors/url_to_croissant.py"))
    if not os.path.exists(script_path):
        script_path = "convertors/url_to_croissant.py"
        
    cmd = ["python3", script_path, resolved_url, "--elastic"]
    if vision:
        cmd.append("--computer-vision")
    if client_host:
        cmd.extend(["--host", str(client_host).strip()])
    if engine:
        cmd.extend(["--engine", str(engine).strip()])
    if ollama_visual_model:
        cmd.extend(["--ollama-visual-model", str(ollama_visual_model).strip()])
    
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    
    if process.returncode != 0:
        raise HTTPException(status_code=500, detail=f"Conversion failed: {stderr.decode('utf-8')}")
        
    output = stdout.decode('utf-8')
    
    match = re.search(r"Extracted markdown successfully uploaded to vault: (https?://.*?/vault/[^\s]+)", output)
    translated_match = re.search(r"Translated markdown successfully uploaded to vault: (https?://.*?/vault/[^\s]+)", output)
    
    if translated_match:
        redirect_url = translated_match.group(1)
    elif match:
        redirect_url = match.group(1)
    else:
        file_match = re.search(r"Extracted markdown saved to [^/]+/([^/]+)/([a-zA-Z0-9_-]+\.md)", output)
        if file_match:
            redirect_url = f"/vault/doc/{file_match.group(2)}"
        else:
            raise HTTPException(status_code=500, detail="Could not determine generated filename from output")
            
    if redirect_url.startswith("http"):
        redirect_url = "/vault/doc/" + redirect_url.split("/vault/")[-1]

    # Ensure CDIF JSON-LD is generated and registered for uploaded files with CSV data
    try:
        import csv as _csv, hashlib as _hashlib, io as _io
        from minio import Minio as _Minio
        _doc_id = redirect_url.rstrip("/").split("/")[-1].replace(".md", "")
        _m_url = os.environ.get("MINIO_URL", "http://minio:9000").replace("http://", "").replace("https://", "")
        _m = _Minio(_m_url, access_key=os.environ.get("MINIO_ROOT_USER", "minioadmin"), secret_key=os.environ.get("MINIO_ROOT_PASSWORD", "minioadmin"), secure=False)
        _jld = json.loads(_m.get_object("vault", f"{_doc_id}.jsonld").read().decode("utf-8"))
        _dists = _jld.get("distribution") or []
        if isinstance(_dists, dict):
            _dists = [_dists]
        _has_cdif = any(str(d.get("@id") or d.get("name") or "").endswith("_cdif.jsonld") for d in _dists if isinstance(d, dict))
        if not _has_cdif:
            _rows = []
            try:
                _csv_txt = _m.get_object("vault", f"{_doc_id}.csv").read().decode("utf-8", errors="replace")
                _rows = list(_csv.DictReader(_io.StringIO(_csv_txt)))
            except Exception:
                pass
            _cols = list(_rows[0].keys()) if _rows else ["value"]
            _cdif = {
                "@context": [
                    "https://ddialliance.org/Specification/DDI-CDI/1.0/context.jsonld",
                    {"schema": "https://schema.org/", "cr": "http://mlcommons.org/croissant/", "cdif": "https://w3id.org/cdif/core/1.1/"},
                ],
                "@type": ["schema:Dataset", "cr:Dataset"],
                "conformsTo": ["https://w3id.org/cdif/core/1.1", "https://ddialliance.org/Specification/DDI-CDI/1.0/"],
                "schema:name": _jld.get("name") or _doc_id,
                "schema:description": _jld.get("description") or "",
                "DDICDIModels": [{"@type": "InstanceVariable", "@id": f"#var-{c}", "name": {"name": c}} for c in _cols],
                "observations": _rows,
            }
            _cb = json.dumps(_cdif, indent=2, ensure_ascii=False).encode("utf-8")
            _m.put_object("vault", f"{_doc_id}_cdif.jsonld", _io.BytesIO(_cb), len(_cb), content_type="application/ld+json")
            _host_pfx = f"https://{client_host}" if client_host and "http" not in str(client_host) else (str(client_host).rstrip("/") if client_host else "http://localhost:7070")
            _dists.insert(0, {
                "@type": "cr:FileObject",
                "@id": f"{_doc_id}_cdif.jsonld",
                "name": f"{_doc_id}_cdif.jsonld",
                "description": "DDI-CDI / CDIF JSON-LD observations",
                "contentUrl": f"{_host_pfx}/vault/{_doc_id}_cdif.jsonld",
                "encodingFormat": "application/ld+json",
                "contentSize": f"{len(_cb)} B",
                "sha256": _hashlib.sha256(_cb).hexdigest(),
            })
            _jld["distribution"] = _dists
            _jb = json.dumps(_jld, indent=2, ensure_ascii=False).encode("utf-8")
            _m.put_object("vault", f"{_doc_id}.jsonld", _io.BytesIO(_jb), len(_jb), content_type="application/ld+json")
    except Exception as _cdif_err:
        print(f"Warning: auto-CDIF generation in upload failed: {_cdif_err}", flush=True)

    return {"status": "success", "redirect_url": redirect_url}


@app.post("/api/generic/upload")
async def process_generic_upload(request: Request):
    import os
    import tempfile
    import shutil
    import asyncio
    import re
    from fastapi import HTTPException
    
    form = await request.form()
    file_obj = form.get("file")
    vision_val = form.get("vision", "false")
    vision = str(vision_val).lower() in ("true", "1", "yes", "on")
    host_val = form.get("host")
    engine = form.get("engine")
    ollama_visual_model = form.get("ollama_visual_model")
    
    if not file_obj or not hasattr(file_obj, "filename") or not file_obj.filename:
        raise HTTPException(status_code=400, detail="No file uploaded")
        
    filename = file_obj.filename
    upload_dir = "/tmp/palefire_uploads"
    os.makedirs(upload_dir, exist_ok=True)
    tmp_path = os.path.join(upload_dir, filename)
    
    with open(tmp_path, "wb") as buffer:
        shutil.copyfileobj(file_obj.file, buffer)
        
    client_host = host_val
    if not client_host:
        client_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if not client_host:
        client_host = os.environ.get("HOST") or os.environ.get("MCP_DOMAIN")

    script_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../convertors/url_to_croissant.py"))
    if not os.path.exists(script_path):
        script_path = "convertors/url_to_croissant.py"
        
    cmd = ["python3", script_path, tmp_path, "--elastic"]
    if vision:
        cmd.append("--computer-vision")
    if client_host:
        cmd.extend(["--host", str(client_host).strip()])
    if engine:
        cmd.extend(["--engine", str(engine).strip()])
    if ollama_visual_model:
        cmd.extend(["--ollama-visual-model", str(ollama_visual_model).strip()])
        
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    
    if process.returncode != 0:
        raise HTTPException(status_code=500, detail=f"File processing failed: {stderr.decode('utf-8')}")
        
    output = stdout.decode('utf-8')
    match = re.search(r"Extracted markdown successfully uploaded to vault: (https?://.*?/vault/[^\s]+)", output)
    translated_match = re.search(r"Translated markdown successfully uploaded to vault: (https?://.*?/vault/[^\s]+)", output)
    
    if translated_match:
        redirect_url = translated_match.group(1)
    elif match:
        redirect_url = match.group(1)
    else:
        file_match = re.search(r"Extracted markdown saved to [^/]+/([^/]+)/([a-zA-Z0-9_-]+\.md)", output)
        if file_match:
            redirect_url = f"/vault/doc/{file_match.group(2)}"
        else:
            raise HTTPException(status_code=500, detail="Could not determine generated filename from output")
            
    if redirect_url.startswith("http"):
        redirect_url = "/vault/doc/" + redirect_url.split("/vault/")[-1]

    # Ensure CDIF JSON-LD is generated and registered for uploaded files with CSV data
    try:
        import csv as _csv, hashlib as _hashlib, io as _io
        from minio import Minio as _Minio
        _doc_id = redirect_url.rstrip("/").split("/")[-1].replace(".md", "")
        _m_url = os.environ.get("MINIO_URL", "http://minio:9000").replace("http://", "").replace("https://", "")
        _m = _Minio(_m_url, access_key=os.environ.get("MINIO_ROOT_USER", "minioadmin"), secret_key=os.environ.get("MINIO_ROOT_PASSWORD", "minioadmin"), secure=False)
        _jld = json.loads(_m.get_object("vault", f"{_doc_id}.jsonld").read().decode("utf-8"))
        _dists = _jld.get("distribution") or []
        if isinstance(_dists, dict):
            _dists = [_dists]
        _has_cdif = any(str(d.get("@id") or d.get("name") or "").endswith("_cdif.jsonld") for d in _dists if isinstance(d, dict))
        if not _has_cdif:
            _rows = []
            try:
                _csv_txt = _m.get_object("vault", f"{_doc_id}.csv").read().decode("utf-8", errors="replace")
                _rows = list(_csv.DictReader(_io.StringIO(_csv_txt)))
            except Exception:
                pass
            _cols = list(_rows[0].keys()) if _rows else ["value"]
            _cdif = {
                "@context": [
                    "https://ddialliance.org/Specification/DDI-CDI/1.0/context.jsonld",
                    {"schema": "https://schema.org/", "cr": "http://mlcommons.org/croissant/", "cdif": "https://w3id.org/cdif/core/1.1/"},
                ],
                "@type": ["schema:Dataset", "cr:Dataset"],
                "conformsTo": ["https://w3id.org/cdif/core/1.1", "https://ddialliance.org/Specification/DDI-CDI/1.0/"],
                "schema:name": _jld.get("name") or _doc_id,
                "schema:description": _jld.get("description") or "",
                "DDICDIModels": [{"@type": "InstanceVariable", "@id": f"#var-{c}", "name": {"name": c}} for c in _cols],
                "observations": _rows,
            }
            _cb = json.dumps(_cdif, indent=2, ensure_ascii=False).encode("utf-8")
            _m.put_object("vault", f"{_doc_id}_cdif.jsonld", _io.BytesIO(_cb), len(_cb), content_type="application/ld+json")
            _host_pfx = f"https://{client_host}" if client_host and "http" not in str(client_host) else (str(client_host).rstrip("/") if client_host else "http://localhost:7070")
            _dists.insert(0, {
                "@type": "cr:FileObject",
                "@id": f"{_doc_id}_cdif.jsonld",
                "name": f"{_doc_id}_cdif.jsonld",
                "description": "DDI-CDI / CDIF JSON-LD observations",
                "contentUrl": f"{_host_pfx}/vault/{_doc_id}_cdif.jsonld",
                "encodingFormat": "application/ld+json",
                "contentSize": f"{len(_cb)} B",
                "sha256": _hashlib.sha256(_cb).hexdigest(),
            })
            _jld["distribution"] = _dists
            _jb = json.dumps(_jld, indent=2, ensure_ascii=False).encode("utf-8")
            _m.put_object("vault", f"{_doc_id}.jsonld", _io.BytesIO(_jb), len(_jb), content_type="application/ld+json")
    except Exception as _cdif_err:
        print(f"Warning: auto-CDIF generation in upload failed: {_cdif_err}", flush=True)

    return {"status": "success", "redirect_url": redirect_url}

@app.post("/api/dataverse/process")
async def process_dataverse(callback: str = None, url: str = None, siteUrl: str = None, datasetPid: str = None, vision: bool = False):
    import base64
    import requests
    import asyncio
    import re
    from fastapi import HTTPException
    
    try:
        if datasetPid:
            if not siteUrl:
                siteUrl = "https://dataverse.harvard.edu"
            dataset_url = f"{siteUrl}/dataset.xhtml?persistentId={datasetPid}"
        elif url:
            url_match = re.search(r'https?://[^\s<>"]+', url)
            dataset_url = url_match.group(0) if url_match else url
        elif callback:
            decoded_callback = base64.b64decode(callback).decode('utf-8')
            response = requests.get(decoded_callback, timeout=15)
            response.raise_for_status()
            data = response.json().get("data", {})
            
            query_params = data.get("queryParameters", {})
            site_url = query_params.get("siteUrl")
            
            signed_urls = data.get("signedUrls", [])
            metadata_url = next((url_info.get("signedUrl") for url_info in signed_urls if url_info.get("name") == "getDatasetVersionMetadata"), None)
            
            if not site_url or not metadata_url:
                raise HTTPException(status_code=400, detail="Invalid callback data structure")
                
            meta_response = requests.get(metadata_url, timeout=15)
            meta_response.raise_for_status()
            persistent_id = meta_response.json().get("data", {}).get("datasetPersistentId")
            
            if not persistent_id:
                raise HTTPException(status_code=400, detail="Could not retrieve persistent ID")
                
            dataset_url = f"{site_url}/dataset.xhtml?persistentId={persistent_id}"
        else:
            raise HTTPException(status_code=400, detail="Missing required parameters")
        
        # Check if we are running in docker (where convertors is at /app/convertors or one level up)
        import os
        script_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../convertors/url_to_croissant.py"))
        if not os.path.exists(script_path):
            script_path = "convertors/url_to_croissant.py"
            
        cmd = ["python3", script_path, dataset_url, "--elastic"]
        if vision:
            cmd.append("--computer-vision")
        
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await process.communicate()
        
        if process.returncode != 0:
            raise HTTPException(status_code=500, detail=f"Conversion failed: {stderr.decode('utf-8')}")
            
        output = stdout.decode('utf-8')
        
        match = re.search(r"Extracted markdown successfully uploaded to vault: (https?://.*?/vault/[^\s]+)", output)
        translated_match = re.search(r"Translated markdown successfully uploaded to vault: (https?://.*?/vault/[^\s]+)", output)
        
        if translated_match:
            redirect_url = translated_match.group(1)
        elif match:
            redirect_url = match.group(1)
        else:
            file_match = re.search(r"Extracted markdown saved to [^/]+/([^/]+)/([a-zA-Z0-9_-]+\.md)", output)
            if file_match:
                redirect_url = f"/vault/doc/{file_match.group(2)}"
            else:
                raise HTTPException(status_code=500, detail="Could not determine generated filename from output")
                
        if redirect_url.startswith("http"):
            redirect_url = "/vault/doc/" + redirect_url.split("/vault/")[-1]
            
        return {"status": "success", "redirect_url": redirect_url}
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error processing dataverse callback: {e}")
        raise HTTPException(status_code=500, detail=str(e))

class GenericProcessRequest(BaseModel):
    url: str
    vision: bool = False
class TextProcessRequest(BaseModel):
    text: str

@app.post("/api/text/process")
async def process_text(request: TextProcessRequest):
    import os
    import tempfile
    import asyncio
    import re
    from fastapi import HTTPException
    
    try:
        if not request.text or not request.text.strip():
            raise HTTPException(status_code=400, detail="Text cannot be empty")
            
        with tempfile.NamedTemporaryFile(mode='w', suffix='.md', delete=False) as f:
            f.write(request.text)
            temp_path = f.name
            
        script_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../convertors/url_to_croissant.py"))
        if not os.path.exists(script_path):
            script_path = "convertors/url_to_croissant.py"
            
        cmd = ["python3", script_path, temp_path, "--is-file", "--elastic"]
        
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await process.communicate()
        
        # Cleanup temp file
        try:
            os.unlink(temp_path)
        except Exception:
            pass
            
        if process.returncode != 0:
            raise HTTPException(status_code=500, detail=f"Conversion failed: {stderr.decode('utf-8')}")
            
        output = stdout.decode('utf-8')
        
        match = re.search(r"Extracted markdown successfully uploaded to vault: (https?://.*?/vault/[^\s]+)", output)
        if match:
            redirect_url = match.group(1)
        else:
            file_match = re.search(r"Extracted markdown saved to [^/]+/([^/]+)/([a-zA-Z0-9_-]+\.md)", output)
            if file_match:
                redirect_url = f"/vault/doc/{file_match.group(2)}"
            else:
                raise HTTPException(status_code=500, detail="Could not determine generated filename from output")
                
        if redirect_url.startswith("http"):
            redirect_url = "/vault/doc/" + redirect_url.split("/vault/")[-1]
            
        return {"status": "success", "redirect_url": redirect_url}
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))



@app.get("/logo.png")
async def serve_logo_main():
    import os
    from fastapi.responses import FileResponse
    path = "/app/static/logo.png"
    if not os.path.exists(path): path = "api/static/logo.png"
    return FileResponse(path)

def _odrl_base_dir():
    base = "/app/.odrl"
    if not os.path.exists(base):
        base = os.path.expanduser("~/.odrl")
    return base


def _resolve_did_name(did: str) -> dict:
    """Resolve a DID to a name/email dict via universal resolver."""
    import urllib.request, json
    try:
        url = f"https://dev.uniresolver.io/1.0/identifiers/{did}"
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        with urllib.request.urlopen(req, timeout=8) as resp:
            doc = json.loads(resp.read())
        # Resolver returns doc directly OR wrapped in didDocument
        services = doc.get("service") or doc.get("didDocument", {}).get("service", [])
        for svc in (services or []):
            payload = svc.get("payload", {})
            name = payload.get("name")
            email = payload.get("email") or payload.get("orcid") or did
            if name:
                return {"name": name, "preferred_username": name, "email": email, "orcid": payload.get("orcid")}
    except Exception as e:
        print(f"DID resolve error: {e}")
    # fallback: short DID
    short = did.split(":")[-1][:12]
    return {"name": f"did_{short}", "preferred_username": f"did_{short}", "email": did}


def get_user_info_from_odrl(request=None):
    """Return user dict for the currently authenticated user (via auth_did cookie)."""
    import json
    if not request:
        return {"name": "Guest", "did": "did:oyd:guest", "certificate": "guest_cert"}
    did = request.cookies.get("auth_did")
    if not did:
        return {"name": "Guest", "did": "did:oyd:guest", "certificate": "guest_cert"}
    safe_did = "".join(c for c in did if c.isalnum() or c in ":-")
    user_file = os.path.join(_odrl_base_dir(), "users", f"{safe_did}.json")
    if os.path.exists(user_file):
        try:
            with open(user_file) as f:
                data = json.load(f)
                data["did"] = did
                return data
        except Exception:
            pass
    return {"name": "Guest", "did": "did:oyd:guest", "certificate": "guest_cert"}



def check_palefire_enabled():
    import os
    if os.environ.get("PALEFIRE", "").lower() in ("true", "1", "yes"):
        return True
    profile_name = os.environ.get("PROFILE_NAME", "")
    candidates = []
    if profile_name:
        candidates.append(f"profiles/{profile_name}.env")
        candidates.append(f"/app/profiles/{profile_name}.env")
    candidates.extend(["profiles/asknowmuseum.env", "/app/profiles/asknowmuseum.env"])
    for path in candidates:
        if os.path.exists(path):
            try:
                with open(path) as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("#"): continue
                        if line.startswith("PALEFIRE="):
                            val = line.split("=", 1)[1].strip().strip("\"'").lower()
                            return val in ("true", "1", "yes")
            except Exception:
                pass
    return False


def render_html_template(file_path: str, request=None, auth_status=None):
    import os
    with open(file_path, 'r', encoding='utf-8') as f:
        html = f.read()
    
    logo_url = os.environ.get("VAULT_LOGO_URL", "/logo.png")
    logo_html = f'<a href="/" style="display:flex; align-items:center; justify-content:center; text-decoration:none; padding: 10px;"><img src="{logo_url}" style="max-width: 100%; max-height: 100%; object-fit: contain;" alt="Logo" /></a>' if logo_url else ""
    
    footer_html = os.environ.get("VAULT_FOOTER_HTML", """            <span>Ghostwriter 2.0 UI | Semantic Croissant engine with CDIF playbook 1.1</span>""")
    footer_template_path = os.environ.get("VAULT_FOOTER_TEMPLATE", "").strip()
    if footer_template_path:
        for candidate in (footer_template_path, os.path.join("/app", footer_template_path)):
            if os.path.isfile(candidate):
                with open(candidate, 'r', encoding='utf-8') as tf:
                    footer_html = tf.read()
                break

    header_html = ""
    header_template_path = os.environ.get("VAULT_HEADER_TEMPLATE", "").strip()
    if header_template_path:
        for candidate in (header_template_path, os.path.join("/app", header_template_path)):
            if os.path.isfile(candidate):
                with open(candidate, 'r', encoding='utf-8') as tf:
                    header_html = tf.read()
                break

    html = html.replace('{{VAULT_LOGO_HTML}}', logo_html)
    html = html.replace('{{VAULT_FOOTER_HTML}}', footer_html)
    if header_html:
        if '{{VAULT_HEADER_HTML}}' in html:
            html = html.replace('{{VAULT_HEADER_HTML}}', header_html)
        else:
            import re as _re
            html = _re.sub(r'(<body\b[^>]*>)', r'\1\n' + header_html, html, count=1, flags=_re.IGNORECASE)
    
    palefire_display = "flex" if check_palefire_enabled() else "none"
    html = html.replace('{{PALEFIRE_DISPLAY}}', palefire_display)
    
    if '{{LOGIN_BUTTON_HTML}}' in html and request:
        try:
            html = html.replace('{{LOGIN_BUTTON_HTML}}', get_login_button_html(request))
        except:
            pass
            
    if auth_status and '{{AUTH_STATUS}}' in html:
        html = html.replace('{{AUTH_STATUS}}', auth_status)
        
    return html

def get_login_button_html(request=None):
    user = get_user_info_from_odrl(request)
    if user and user.get("name"):
        name = user["name"]
        if name.startswith("did:"):
            name = "User"
        orcid = user.get("orcid", "")
        orcid_badge = f'<br><small style="font-size:11px;color:#888;font-weight:normal;">ORCID {orcid}</small>' if orcid else ""
        
        if name == "Guest":
            return '<div style="position:relative; display:inline-block;"><button class="theme-toggle" onclick="window.location.href=\'/login\'" style="background-color: #4285f4; color: white; border: none; font-weight: 500;">Login</button></div>'

        return f'''<div style="position:relative; display:inline-block;" id="user-menu-container">
            <button class="theme-toggle" onclick="document.getElementById('user-dropdown').style.display = document.getElementById('user-dropdown').style.display === 'block' ? 'none' : 'block'" style="background-color: transparent; color: inherit; border: 1px solid var(--border-color, #ccc); font-size: 1.2rem; padding: 4px 10px; border-radius: 50%; cursor: pointer;">👤</button>
            <div id="user-dropdown" style="display:none; position:absolute; top:100%; right:0; background:var(--bg-color, white); border:1px solid var(--border-color, #ccc); border-radius:4px; box-shadow:0 2px 10px rgba(0,0,0,0.1); z-index:1000; margin-top:5px; min-width:200px;">
                <div style="padding: 12px 15px; border-bottom: 1px solid var(--border-color, #eee); color: var(--text-color, #333); font-size: 14px; white-space: nowrap; font-weight: bold;">
                    {name}{orcid_badge}
                </div>
                <button onclick="if(confirm('Log out?')) {{ document.cookie='auth_did=; expires=Thu, 01 Jan 1970 00:00:00 UTC; path=/;'; fetch('/api/auth/logout', {{method:'POST'}}).then(()=>window.location.href='/'); }}" style="width:100%; padding:10px 15px; text-align:left; background:none; border:none; cursor:pointer; font-size:14px; color:#d93025; border-radius: 0 0 4px 4px;">Logout</button>
            </div>
            <script>
                document.addEventListener('click', function(e) {{
                    if (document.getElementById('user-menu-container') && !document.getElementById('user-menu-container').contains(e.target)) {{
                        document.getElementById('user-dropdown').style.display = 'none';
                    }}
                }});
            </script>
        </div>'''
    else:
        return '<div style="position:relative; display:inline-block;"><button class="theme-toggle" onclick="window.location.href=\'/login\'" style="background-color: #4285f4; color: white; border: none; font-weight: 500;">Login</button></div>'

def get_auth_headers(base_headers=None):
    headers = base_headers.copy() if base_headers else {}
    token = get_odrl_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers

@app.post("/api/auth/logout")
async def api_auth_logout(request: Request):
    from fastapi.responses import JSONResponse
    resp = JSONResponse({"success": True})
    resp.delete_cookie("auth_did", path="/")
    return resp


@app.get("/api/auth/status")
async def api_auth_status(request: Request):
    from fastapi.responses import JSONResponse
    import json
    # 1. Check session_id (post-login handshake: sets cookie)
    session_id = request.query_params.get("session_id")
    if session_id:
        safe_session = "".join(c for c in session_id if c.isalnum())
        session_file = os.path.join(_odrl_base_dir(), "sessions", f"{safe_session}.txt")
        if os.path.exists(session_file):
            with open(session_file) as f:
                did = f.read().strip()
            user_file = os.path.join(_odrl_base_dir(), "users", "".join(c for c in did if c.isalnum() or c in ":-") + ".json")
            if os.path.exists(user_file):
                with open(user_file) as f:
                    user = json.load(f)
                resp = JSONResponse({"authenticated": True, "user": user})
                resp.set_cookie("auth_did", did, max_age=86400 * 30, path="/", samesite="lax")
                return resp
    # 2. Check cookie
    user = get_user_info_from_odrl(request)
    if user:
        return JSONResponse({"authenticated": True, "user": user})
    return JSONResponse({"authenticated": False})


@app.post("/api/auth/save")
async def api_auth_save(request: Request):
    """Accept a Verifiable Credential OR a raw DID document, resolve the user name, and create a session."""
    from fastapi.responses import JSONResponse
    import json
    try:
        data = await request.json()
        session_id = request.query_params.get("session_id", "")
        safe_session = "".join(c for c in session_id if c.isalnum())

        did = None
        user_profile = None

        # Case 1: Verifiable Credential (wallet callback format)
        if "credentialSubject" in data and "proof" in data:
            subject = data["credentialSubject"]
            # credentialSubject may be a DID string or an object with .id
            did = subject if isinstance(subject, str) else subject.get("id", "")
            if did:
                user_profile = _resolve_did_name(did)

        # Case 2: Raw DID document
        elif "did" in data and "did_document" in data:
            did = data["did"]
            services = data.get("did_document", {}).get("service", [])
            for svc in services:
                payload = svc.get("payload", {})
                name = payload.get("name")
                if name:
                    user_profile = {
                        "name": name,
                        "preferred_username": name,
                        "email": payload.get("email") or payload.get("orcid") or did,
                        "orcid": payload.get("orcid"),
                    }
                    break
            if not user_profile and did:
                user_profile = _resolve_did_name(did)

        if not did or not user_profile:
            return JSONResponse({"success": False, "error": "Could not extract DID or user profile from payload"})

        safe_did = "".join(c for c in did if c.isalnum() or c in ":-")
        base = _odrl_base_dir()
        os.makedirs(os.path.join(base, "users"), exist_ok=True)
        os.makedirs(os.path.join(base, "sessions"), exist_ok=True)

        # Save user profile
        with open(os.path.join(base, "users", f"{safe_did}.json"), "w") as f:
            json.dump(user_profile, f)

        # Save session → DID mapping
        if safe_session:
            with open(os.path.join(base, "sessions", f"{safe_session}.txt"), "w") as f:
                f.write(did)

        # Also set cookie immediately in the response (for same-origin callbacks)
        resp = JSONResponse({"success": True, "user": user_profile})
        resp.set_cookie("auth_did", did, max_age=86400 * 30, path="/", samesite="lax")
        return resp

    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)})


@app.post("/api/auth/debug")
async def api_auth_debug(request: Request):
    from fastapi.responses import JSONResponse
    import json
    try:
        data = await request.json()
        with open("/tmp/auth_debug.log", "a") as f:
            f.write(json.dumps(data) + "\n")
        return JSONResponse({"success": True})
    except Exception as e:
        return JSONResponse({"success": False})

@app.get("/")
async def view_index(request: Request):
    import os
    from fastapi.responses import HTMLResponse
    file_path = os.path.join(os.path.dirname(__file__), "static/index.html")
    if not os.path.exists(file_path):
        file_path = "api/static/index.html" # fallback
    
    return HTMLResponse(content=render_html_template(file_path, request))

@app.get("/vault/doc/raw/{es_id}")
async def proxy_vault_doc_raw(es_id: str, request: Request):
    import httpx
    from fastapi import Response
    headers = {}
    cookie = request.headers.get("cookie")
    if cookie:
        headers["cookie"] = cookie
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(f"http://mcp:7070/vault/doc/raw/{es_id}", headers=headers)
        return Response(content=resp.content, status_code=resp.status_code,
                        media_type=resp.headers.get("content-type", "text/markdown"))

@app.post("/vault/doc/faq/{es_id}")
async def proxy_vault_doc_faq(es_id: str, request: Request):
    import httpx
    from fastapi import Response
    headers = {"Content-Type": "application/json"}
    cookie = request.headers.get("cookie")
    if cookie:
        headers["cookie"] = cookie
    body = await request.body()
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(f"http://mcp:7070/vault/doc/faq/{es_id}", content=body, headers=headers)
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/json"),
        )

@app.post("/vault/doc/import")
async def proxy_vault_doc_import(request: Request):
    import httpx
    from fastapi import Response
    headers = {}
    if "content-type" in request.headers:
        headers["Content-Type"] = request.headers["content-type"]
    cookie = request.headers.get("cookie")
    if cookie:
        headers["cookie"] = cookie
    body = await request.body()
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post("http://mcp:7070/vault/doc/import", content=body, headers=headers)
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/json"),
        )

@app.get("/vault/doc/export/{es_id}")
async def proxy_vault_doc_export(es_id: str, request: Request):
    import httpx
    from fastapi import Response
    headers = {}
    cookie = request.headers.get("cookie")
    if cookie:
        headers["cookie"] = cookie
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.get(f"http://mcp:7070/vault/doc/export/{es_id}", headers=headers)
        resp_headers = {}
        if "content-disposition" in resp.headers:
            resp_headers["Content-Disposition"] = resp.headers["content-disposition"]
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/zip"),
            headers=resp_headers,
        )

@app.post("/vault/doc/update/{es_id}")
async def proxy_vault_doc_update(es_id: str, request: Request):
    import httpx
    from fastapi import Response
    headers = {"Content-Type": "application/json"}
    cookie = request.headers.get("cookie")
    if cookie:
        headers["cookie"] = cookie
    body = await request.body()
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(f"http://mcp:7070/vault/doc/update/{es_id}", content=body, headers=headers)
        return Response(content=resp.content, status_code=resp.status_code,
                        media_type=resp.headers.get("content-type", "application/json"))

@app.get("/vault/doc/{filename:path}")
async def view_vault_doc(filename: str, request: Request):
    user_agent = request.headers.get("user-agent", "").lower()
    accept = request.headers.get("accept", "").lower()
    is_bot = any(bot in user_agent for bot in ["bot", "spider", "crawl", "claude", "gpt", "anthropic", "curl", "wget", "python"])
    
    doc_id = filename
    if doc_id.endswith("/annotations"):
        doc_id = doc_id.rsplit("/", 1)[0]
    
    if is_bot or "application/json" in accept or "application/ld+json" in accept or "text/markdown" in accept or "go-http-client" in user_agent or "node-fetch" in user_agent or "axios" in user_agent:
        import httpx
        from fastapi import Response
        async with httpx.AsyncClient(timeout=15.0) as client:
            if "json" in accept:
                resp = await client.get(f"http://mcp:7070/vault/{doc_id}.jsonld")
                return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))
            else:
                clean_id = doc_id
                for suf in (".md", ".jsonld", ".json"):
                    if clean_id.endswith(suf):
                        clean_id = clean_id[:-len(suf)]
                        break
                resp = await client.get(f"http://mcp:7070/vault/doc/raw/{doc_id}")
                body_text = resp.text if resp.status_code == 200 else ""
                # For AI/bot clients, inline the actual markdown and companion files (Agents.md, FAQ.md)
                # so tools like Claude web_fetch get the full transcript without needing secondary fetches.
                if is_bot and resp.status_code == 200:
                    parts = []
                    if body_text.lstrip().startswith("<div"):
                        try:
                            md_r = await client.get(f"http://mcp:7070/vault/{clean_id}.md")
                            if md_r.status_code == 200 and not md_r.text.lstrip().startswith("<div"):
                                parts.append(md_r.text)
                            else:
                                parts.append(body_text)
                        except Exception:
                            parts.append(body_text)
                    else:
                        parts.append(body_text)

                    for comp_suffix, comp_label in (("_Agents.md", "Transcript / Agents.md"), ("_FAQ.md", "FAQ.md")):
                        try:
                            cr = await client.get(f"http://mcp:7070/vault/{clean_id}{comp_suffix}")
                            if cr.status_code == 200 and cr.text.strip():
                                parts.append(f"\n\n---\n\n## {comp_label}\n\n{cr.text.strip()}")
                        except Exception:
                            pass

                    combined = "\n".join(parts).encode("utf-8")
                    return Response(content=combined, status_code=200, media_type="text/markdown; charset=utf-8")

                return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "text/markdown"))
            
    import os
    file_path = os.path.join(os.path.dirname(__file__), "static/doc_viewer.html")
    if not os.path.exists(file_path):
        file_path = "api/static/doc_viewer.html" # fallback
    from fastapi.responses import HTMLResponse
    return HTMLResponse(content=render_html_template(file_path, request=None))

@app.post("/vault/approve/{es_id}")
async def proxy_vault_approve(request: Request, es_id: str):
    import httpx
    from fastapi import Response
    from fastapi.responses import JSONResponse
    mcp_base = "http://mcp:7070"
    async with httpx.AsyncClient() as client:
        body = await request.body()
        headers = {}
        if "content-type" in request.headers:
            headers["Content-Type"] = request.headers["content-type"]
        
        try:
            response = await client.post(
                f"{mcp_base}/vault/approve/{es_id}", 
                content=body, 
                headers=headers,
                timeout=60.0
            )
            return Response(content=response.content, status_code=response.status_code, headers=dict(response.headers))
        except httpx.RequestError as e:
            return JSONResponse({"success": False, "error": f"Failed to reach MCP server: {str(e)}"}, status_code=502)

@app.get("/vault/{filename:path}")
async def get_vault_file(filename: str):
    minio_base = os.environ.get("MINIO_GLOBAL_HOST", "").strip().rstrip("/") or os.environ.get("MINIO_URL", "http://minio:9000")
    
    KNOWN_VAULT_EXTS = ('.md', '.jsonld', '.json', '.gz', '.csv', '.xlsx', '.xls', '.ods', '.tsv', '.html',
                        '.jpg', '.jpeg', '.png', '.webp', '.tiff', '.bmp', '.pdf', '.txt', '.doc', '.docx')
    if not any(filename.lower().endswith(ext) for ext in KNOWN_VAULT_EXTS):
        filename += ".md"
        
    from minio import Minio
    from fastapi.responses import Response
    endpoint = minio_base.replace("http://", "").replace("https://", "")
    m_client = Minio(endpoint, access_key=os.environ.get("MINIO_ROOT_USER", "minioadmin"), secret_key=os.environ.get("MINIO_ROOT_PASSWORD", "minioadmin"), secure=False)

    # Determine media type
    import mimetypes
    guessed_type, _ = mimetypes.guess_type(filename)
    media_type = guessed_type or "application/octet-stream"
    if filename.endswith(".md"): media_type = "text/markdown; charset=utf-8"
    elif filename.endswith(".jsonld") or filename.endswith(".json"): media_type = "application/ld+json; charset=utf-8"
    elif filename.endswith(".csv"): media_type = "text/csv; charset=utf-8"
    elif filename.endswith(".xlsx"): media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif filename.endswith(".tsv"): media_type = "text/tab-separated-values; charset=utf-8"
    elif filename.endswith(".html"): media_type = "text/html; charset=utf-8"
    elif filename.endswith(".gz"): media_type = "application/gzip"

    # 1. Try reading directly from MinIO
    try:
        res = m_client.get_object("vault", filename)
        data = res.read()
        res.close()
        res.release_conn()
        return Response(content=data, media_type=media_type)
    except Exception:
        # Check with .gz
        if not filename.endswith(".gz"):
            try:
                res_gz = m_client.get_object("vault", filename + ".gz")
                data_gz = res_gz.read()
                res_gz.close()
                res_gz.release_conn()
                return Response(content=data_gz, media_type="application/gzip")
            except Exception:
                pass

    # 2. If JSON-LD not in MinIO, fallback to Elasticsearch
    if filename.endswith(".jsonld"):
        try:
            es_id = filename[:-7]
            es_url = os.environ.get("ELASTICSEARCH_URL", "http://elasticsearch:9200").rstrip("/")
            async with httpx.AsyncClient(timeout=5.0) as check_client:
                es_resp = await check_client.get(f"{es_url}/croissant/_doc/{es_id}")
                if es_resp.status_code == 200:
                    es_data = es_resp.json().get("_source", {})
                    es_data.pop("_full_text", None)
                    es_data.pop("_markdown_text", None)
                    es_data.pop("_source_url", None)
                    import json
                    data = json.dumps(es_data, indent=2).encode("utf-8")
                    return Response(content=data, media_type="application/ld+json; charset=utf-8")
        except Exception:
            pass

    return Response(content="File not found in vault", status_code=404)

@app.get("/search")
def search_keyword(q: str, limit: int = 100, page: int = 1):
    try:
        sorted_datasets = search_datasets(q)
        offset = (page - 1) * limit
        page_datasets = sorted_datasets[offset:offset+limit]
        
        bindings = get_datasets_properties(page_datasets)
        
        # Sort bindings based on page_datasets order
        order_map = {ds: i for i, ds in enumerate(page_datasets)}
        
        # Format similar to raw SPARQL response but grouped and ordered
        results = []
        grouped = {}
        for b in bindings:
            ds = b["dataset"]["value"]
            if ds not in grouped:
                grouped[ds] = {
                    "dataset": b["dataset"],
                    "name": b.get("name"),
                    "description": b.get("description"),
                    "url": b.get("url"),
                    "creator_name": b.get("creator_name"),
                    "citation": b.get("citation"),
                    "identifier": b.get("identifier"),
                    "keywords": set()
                }
            if "keyword" in b:
                grouped[ds]["keywords"].add(b["keyword"]["value"])
        
        for ds in page_datasets:
            if ds in grouped:
                g = grouped[ds]
                item = {
                    "dataset": g["dataset"],
                }
                if g["name"]: item["name"] = g["name"]
                if g["description"]: item["description"] = g["description"]
                if g["url"]: item["url"] = g["url"]
                if g["creator_name"]: item["creator_name"] = g["creator_name"]
                if g["citation"]: item["citation"] = g["citation"]
                if g["identifier"]: item["identifier"] = g["identifier"]
                if g["keywords"]: 
                    item["keyword"] = {"type": "literal", "value": list(g["keywords"])[0]} # Search returns first keyword
                results.append(item)
                
        return {
            "status": "success",
            "page": page,
            "limit": limit,
            "data": results
        }
    except Exception as e:
        return {"error": f"Failed to perform search: {str(e)}"}, 500

from fastapi.responses import PlainTextResponse

@app.get("/croissant")
def get_croissant_catalog(id: str = None, q: str = None, limit: int = 500, page: int = 1, format: str = "json-ld"):
    if id:
        if id.startswith("doi:"):
            id = "https://doi.org/" + id[4:]
            
        # User requested a specific dataset ID
        filter_str = f"_:{id}" if id.startswith("bn") else id
        filter_str_alt = filter_str.replace("https://", "http://") if "https://" in filter_str else filter_str.replace("http://", "https://")
        
        base_subquery = f"""
        SELECT ?dataset WHERE {{
          {{ ?dataset a schema:Dataset }} UNION {{ ?dataset a schema_http:Dataset }} UNION {{ ?dataset a cr:Dataset }}
          OPTIONAL {{ ?dataset schema:url|schema_http:url ?u1 }}
          OPTIONAL {{ ?dataset schema:contentUrl|schema_http:contentUrl ?u2 }}
          FILTER(STR(?dataset) = "{filter_str}" || STR(?u1) = "{filter_str}" || STR(?u2) = "{filter_str}" || STR(?dataset) = "{filter_str_alt}" || STR(?u1) = "{filter_str_alt}" || STR(?u2) = "{filter_str_alt}")
        }}
        """
        
        # Level 1
        q1 = f"""
        PREFIX schema: <https://schema.org/>
        PREFIX schema_http: <http://schema.org/>
        PREFIX cr: <http://mlcommons.org/croissant/>
        SELECT ?dataset ?p1 ?o1 WHERE {{
          {{ {base_subquery} }}
          ?dataset ?p1 ?o1 .
        }}
        """
        
        # Level 2
        q2 = f"""
        PREFIX schema: <https://schema.org/>
        PREFIX schema_http: <http://schema.org/>
        PREFIX cr: <http://mlcommons.org/croissant/>
        SELECT ?dataset ?p1 ?o1 ?p2 ?o2 WHERE {{
          {{ {base_subquery} }}
          ?dataset ?p1 ?o1 .
          ?o1 ?p2 ?o2 .
        }}
        """
        
        # Level 3
        q3 = f"""
        PREFIX schema: <https://schema.org/>
        PREFIX schema_http: <http://schema.org/>
        PREFIX cr: <http://mlcommons.org/croissant/>
        SELECT ?dataset ?p1 ?o1 ?p2 ?o2 ?p3 ?o3 WHERE {{
          {{ {base_subquery} }}
          ?dataset ?p1 ?o1 .
          ?o1 ?p2 ?o2 .
          ?o2 ?p3 ?o3 .
        }}
        """
        
        # Level 4
        q4 = f"""
        PREFIX schema: <https://schema.org/>
        PREFIX schema_http: <http://schema.org/>
        PREFIX cr: <http://mlcommons.org/croissant/>
        SELECT ?dataset ?p1 ?o1 ?p2 ?o2 ?p3 ?o3 ?p4 ?o4 WHERE {{
          {{ {base_subquery} }}
          ?dataset ?p1 ?o1 .
          ?o1 ?p2 ?o2 .
          ?o2 ?p3 ?o3 .
          ?o3 ?p4 ?o4 .
        }}
        """
        
        # Level 5
        q5 = f"""
        PREFIX schema: <https://schema.org/>
        PREFIX schema_http: <http://schema.org/>
        PREFIX cr: <http://mlcommons.org/croissant/>
        SELECT ?dataset ?p1 ?o1 ?p2 ?o2 ?p3 ?o3 ?p4 ?o4 ?p5 ?o5 WHERE {{
          {{ {base_subquery} }}
          ?dataset ?p1 ?o1 .
          ?o1 ?p2 ?o2 .
          ?o2 ?p3 ?o3 .
          ?o3 ?p4 ?o4 .
          ?o4 ?p5 ?o5 .
        }}
        """
        
        def run_q(query):
            encoded = urllib.parse.urlencode({"query": query})
            url = f"{QLEVER_URL}/?{encoded}"
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(req) as response:
                return json.loads(response.read().decode()).get("results", {}).get("bindings", [])
                
        try:
            print(q1, flush=True)
            b1 = run_q(q1)
            print(f"b1: {b1}", flush=True)
            if not b1:
                # Fallback to Elasticsearch search
                es_url = "http://elasticsearch:9200"
                # Extract the most unique part (last 6 chars) for the query, if it looks like a DOI
                short_id = id.split("/")[-1] if "/" in id else id
                es_query = {
                    "query": {
                        "query_string": {
                            "query": f"*{short_id}*",
                            "fields": ["url", "schema:url", "identifier", "@id", "sameAs"]
                        }
                    }
                }
                try:
                    req = urllib.request.Request(f"{es_url}/_search", data=json.dumps(es_query).encode(), headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=5) as response:
                        res_json = json.loads(response.read().decode())
                        hits = res_json.get("hits", {}).get("hits", [])
                        for hit in hits:
                            src = hit["_source"]
                            raw = src.get("_markdown_text", "")
                            # Verify the actual full id is in the markdown source (e.g. url, identifier)
                            if id in raw:
                                parsed = json.loads(raw)
                                return parsed
                except Exception as e:
                    print(f"ES fallback failed: {e}", flush=True)
                
                return {"error": "Dataset not found"}
                
            b2 = run_q(q2)
            b3 = run_q(q3)
            b4 = run_q(q4)
            b5 = run_q(q5)
            
            # Reconstruct the JSON-LD tree
            nodes = {}
            
            def add_prop(subj, p, obj_val, obj_type):
                if subj not in nodes:
                    nodes[subj] = {}
                # QLever returns full URIs for predicates
                prop = p.replace("https://schema.org/", "schema:").replace("http://schema.org/", "schema:")
                prop = prop.replace("http://mlcommons.org/croissant/", "cr:")
                prop = prop.replace("http://www.w3.org/1999/02/22-rdf-syntax-ns#type", "@type")
                
                if obj_type == "uri":
                    obj = obj_val.replace("https://schema.org/", "schema:").replace("http://schema.org/", "schema:")
                elif obj_type == "bnode":
                    obj = {"@id": obj_val}
                else:
                    obj = obj_val
                    
                if prop not in nodes[subj]:
                    nodes[subj][prop] = []
                
                # Check if obj is already in list (for uniqueness)
                if obj not in nodes[subj][prop]:
                    nodes[subj][prop].append(obj)

            # Process bindings
            for b in b1:
                ds = b["dataset"]["value"]
                add_prop(ds, b["p1"]["value"], b["o1"]["value"], b["o1"]["type"])
                
            for b in b2:
                o1 = b["o1"]["value"]
                add_prop(o1, b["p2"]["value"], b["o2"]["value"], b["o2"]["type"])
                
            for b in b3:
                o2 = b["o2"]["value"]
                add_prop(o2, b["p3"]["value"], b["o3"]["value"], b["o3"]["type"])
                
            for b in b4:
                o3 = b["o3"]["value"]
                add_prop(o3, b["p4"]["value"], b["o4"]["value"], b["o4"]["type"])
                
            for b in b5:
                o4 = b["o4"]["value"]
                add_prop(o4, b["p5"]["value"], b["o5"]["value"], b["o5"]["type"])
                
            # Expand nested nodes
            def expand(node_id):
                if node_id not in nodes:
                    return {"@id": node_id}
                expanded = {}
                for k, vlist in nodes[node_id].items():
                    expanded_vlist = []
                    for v in vlist:
                        if isinstance(v, dict) and "@id" in v:
                            if v["@id"] in nodes:
                                expanded_vlist.append(expand(v["@id"]))
                            else:
                                expanded_vlist.append(v)
                        else:
                            expanded_vlist.append(v)
                    # Flatten single element lists except for specific properties that require lists
                    if len(expanded_vlist) == 1 and k != "schema:dataset":
                        expanded[k] = expanded_vlist[0]
                    else:
                        expanded[k] = expanded_vlist
                # Make sure @id is preserved
                if not node_id.startswith("bn"):
                    expanded["@id"] = node_id
                return expanded
                
            root_id = b1[0]["dataset"]["value"]
            full_record = expand(root_id)
            full_record["@context"] = {
                "schema": "https://schema.org/",
                "cr": "http://mlcommons.org/croissant/"
            }
            return full_record

        except Exception as e:
            return {"error": f"Failed to fetch full record: {str(e)}"}

    else:
        # Catalog logic with optional search ranking
        try:
            if q:
                sorted_datasets = search_datasets(q)
                offset = (page - 1) * limit
                page_datasets = sorted_datasets[offset:offset+limit]
                bindings = get_datasets_properties(page_datasets)
            else:
                offset = (page - 1) * limit
                sparql = f"""
                PREFIX schema: <https://schema.org/>
                PREFIX schema_http: <http://schema.org/>
                PREFIX cr: <http://mlcommons.org/croissant/>
                
                SELECT DISTINCT ?dataset ?name ?description ?keyword ?url ?creator_name ?citation ?identifier
                WHERE {{
                  {{ ?dataset a schema:Dataset . }}
                  UNION
                  {{ ?dataset a schema_http:Dataset . }}
                  UNION
                  {{ ?dataset a cr:Dataset . }}
                  
                  OPTIONAL {{
                    {{ ?dataset schema:name ?name }} UNION {{ ?dataset schema_http:name ?name }}
                  }}
                  OPTIONAL {{
                    {{ ?dataset schema:description ?description }} UNION {{ ?dataset schema_http:description ?description }}
                  }}
                  OPTIONAL {{
                    {{ ?dataset schema:keywords ?keyword }} UNION {{ ?dataset schema_http:keywords ?keyword }}
                  }}
                  OPTIONAL {{
                    {{ ?dataset schema:url ?url }} UNION {{ ?dataset schema_http:url ?url }}
                  }}
                  OPTIONAL {{
                    {{ ?dataset schema:creator ?creator_node }} UNION {{ ?dataset schema_http:creator ?creator_node }}
                    {{ ?creator_node schema:name ?creator_name }} UNION {{ ?creator_node schema_http:name ?creator_name }}
                  }}
                  OPTIONAL {{
                    ?dataset cr:citeAs ?citation
                  }}
                  OPTIONAL {{
                    {{ ?dataset schema:identifier ?identifier }} UNION {{ ?dataset schema_http:identifier ?identifier }}
                  }}
                }}
                ORDER BY ?dataset
                LIMIT {limit}
                OFFSET {offset}
                """
                encoded_query = urllib.parse.urlencode({"query": sparql}).encode("utf-8")
                url = f"{QLEVER_URL}/"
                req = urllib.request.Request(
                    url, 
                    data=encoded_query,
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/x-www-form-urlencoded"
                    }
                )
                with urllib.request.urlopen(req) as response:
                    data = json.loads(response.read().decode())
                    bindings = data.get("results", {}).get("bindings", [])
                    page_datasets = [] # Not used for ordering when q is None
                    
            datasets = {}
            for b in bindings:
                ds_id = b.get("dataset", {}).get("value", "")
                if not ds_id: continue
                
                if ds_id not in datasets:
                    datasets[ds_id] = {
                        "@type": "schema:Dataset",
                        "@id": ds_id,
                        "schema:name": b.get("name", {}).get("value", ""),
                        "schema:description": b.get("description", {}).get("value", ""),
                        "schema:keywords": []
                    }
                    if "url" in b:
                        datasets[ds_id]["schema:url"] = b["url"]["value"]
                    if "creator_name" in b:
                        datasets[ds_id]["schema:creator_name"] = b["creator_name"]["value"]
                    if "citation" in b:
                        datasets[ds_id]["cr:citeAs"] = b["citation"]["value"]
                    if "identifier" in b:
                        datasets[ds_id]["schema:identifier"] = b["identifier"]["value"]
                
                keyword = b.get("keyword", {}).get("value", "")
                if keyword and keyword not in datasets[ds_id]["schema:keywords"]:
                    datasets[ds_id]["schema:keywords"].append(keyword)
            
            # Sort datasets according to page_datasets if q is provided
            if q:
                dataset_list = []
                for ds in page_datasets:
                    if ds in datasets:
                        dataset_list.append(datasets[ds])
            else:
                dataset_list = list(datasets.values())
            
            if format == "markdown":
                md = ["# Search Results\n"]
                for ds in dataset_list:
                    name = ds.get("schema:name", "Unknown Dataset")
                    desc = ds.get("schema:description", "No description provided.")
                    url = ds.get("schema:url", "No URL")
                    ds_id = ds.get("@id", "")
                    
                    # Extract persistent identifier (prefer schema:identifier over url if it looks like a DOI)
                    identifier = ds.get("schema:identifier")
                    if not identifier:
                        identifier = url
                        
                    author = ds.get("schema:creator_name", "Unknown Author")
                    citation = ds.get("cr:citeAs", "No citation provided.")
                    
                    primary_id = identifier if (identifier and identifier != "No URL") else ds_id
                    
                    md.append(f"## {name}")
                    md.append(f"**Dataset ID:** `{primary_id}`")
                    if primary_id != ds_id:
                        md.append(f"*(Internal ID: {ds_id})*")
                    md.append(f"**Author:** {author}")
                    md.append(f"**Description:** {desc}\n")
                    md.append(f"**Citation:**\n```\n{citation}\n```\n")
                return PlainTextResponse("\n".join(md))
                
            croissant_export = {
                "@context": {
                    "schema": "https://schema.org/",
                    "cr": "http://mlcommons.org/croissant/"
                },
                "@type": "schema:DataCatalog",
                "schema:name": "Semantic Croissant Catalog",
                "schema:description": f"A catalog of datasets indexed in the system (Page {page}).",
                "schema:dataset": dataset_list
            }
            
            return croissant_export
            
        except Exception as e:
            return {"error": f"Failed to query QLever: {str(e)}"}, 500


@app.get("/health")
def health():
    return {"status": "ok"}



@app.get("/hazard-info")
async def hazard_info(q: str = None):
    """Returns the full HIPs Croissant content with all links and instructions for LLMs. Can filter by HIPs code or description."""
    hips_path = "/app/hips/semantic_croissant.json"
    if not os.path.exists(hips_path):
        raise HTTPException(status_code=404, detail="Hazard Info Profiles not found on server.")
    with open(hips_path, "r") as f:
        data = json.load(f)
        
    if q:
        q_lower = q.lower()
        filtered_datasets = []
        for d in data.get("dataset", []):
            hips_code = d.get("cr:hasPart", {}).get("hipsCode", "").lower()
            name = d.get("name", "").lower()
            desc = d.get("description", "").lower()
            
            if q_lower in hips_code or q_lower in name or q_lower in desc:
                filtered_datasets.append(d)
                
        data["dataset"] = filtered_datasets
        if "cr:recordSet" in data:
            data["cr:recordSet"]["description"] = f"Filtered index of HIPS datasets. Total datasets matching '{q}': {len(filtered_datasets)}."
            
    return data

@app.get("/variables/sparql")
def get_variables_sparql(id: str):
    import urllib.parse
    
    # Unquote in case the LLM sent urlencoded (e.g. doi%3A...)
    id = urllib.parse.unquote(id)
    
    if not id.startswith("bn"):
        # Resolve identifier/URL to a bnode dataset ID first using CONTAINS
        resolve_query = f"""
        SELECT ?dataset WHERE {{
          ?dataset <https://schema.org/identifier>|<http://schema.org/identifier>|<https://schema.org/url>|<http://schema.org/url> ?id .
          FILTER(CONTAINS(STR(?id), "{id}"))
        }} LIMIT 1
        """
        enc_res = urllib.parse.urlencode({"query": resolve_query}).encode("utf-8")
        req_res = urllib.request.Request(f"{QLEVER_URL}/", data=enc_res, headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req_res) as response_res:
                res_bindings = json.loads(response_res.read().decode()).get("results", {}).get("bindings", [])
                if res_bindings and "dataset" in res_bindings[0]:
                    id = res_bindings[0]["dataset"]["value"]
        except:
            pass
            
    filter_str = f"_:{id}" if id.startswith("bn") else id
    filter_str_alt = filter_str.replace("https://", "http://") if "https://" in filter_str else filter_str.replace("http://", "https://")
    
    query = f"""
    PREFIX schema: <https://schema.org/>
    PREFIX schema_http: <http://schema.org/>
    PREFIX cr: <http://mlcommons.org/croissant/>

    SELECT ?dataset ?identifier ?url ?name ?desc ?dataType ?column ?fileObject ?unit WHERE {{
      {{
        SELECT ?dataset ?identifier ?url WHERE {{
          {{ ?dataset a schema:Dataset }} UNION {{ ?dataset a schema_http:Dataset }} UNION {{ ?dataset a cr:Dataset }}
          OPTIONAL {{ ?dataset schema:url|schema_http:url ?u1 }}
          OPTIONAL {{ ?dataset schema:contentUrl|schema_http:contentUrl ?u2 }}
          FILTER(STR(?dataset) = "{filter_str}" || STR(?u1) = "{filter_str}" || STR(?u2) = "{filter_str}" || STR(?dataset) = "{filter_str_alt}" || STR(?u1) = "{filter_str_alt}" || STR(?u2) = "{filter_str_alt}")
        }}
        OPTIONAL {{ ?dataset schema:identifier|schema_http:identifier ?identifier }}
        OPTIONAL {{ ?dataset schema:url|schema_http:url ?url }}
      }}
      
      {{
        ?dataset schema:distribution|schema_http:distribution ?dist .
        ?dist schema:hasPart|schema_http:hasPart|cr:recordSet ?rs .
        ?rs cr:field|cr:hasPart ?field .
      }} UNION {{
        ?dataset schema:hasPart|schema_http:hasPart|cr:recordSet ?rs .
        ?rs cr:field|cr:hasPart ?field .
      }} UNION {{
        ?dataset cr:recordSet ?rs .
        ?rs cr:field ?field .
      }}
      
      ?field a cr:Field .
      
      ?field schema:name|schema_http:name|cr:name ?name .
      
      OPTIONAL {{ ?field schema:description|schema_http:description|cr:description ?desc }}
      OPTIONAL {{ ?field cr:dataType ?dataType }}
      OPTIONAL {{ 
        ?field cr:source ?source .
        ?source cr:extract ?extract .
        ?extract cr:column ?column .
      }}
      OPTIONAL {{ 
        ?field cr:source ?source2 .
        ?source2 cr:fileObject ?fileObjNode .
        ?fileObjNode schema:name|schema_http:name|cr:name ?fileObject .
      }}
      OPTIONAL {{ ?field schema:unitText|schema_http:unitText|cr:unitText|schema:unitCode|schema_http:unitCode ?unit }}
    }} LIMIT 5000
    """
    
    encoded = urllib.parse.urlencode({"query": query}).encode("utf-8")
    url = f"{QLEVER_URL}/"
    req = urllib.request.Request(
        url, 
        data=encoded,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded"
        }
    )
    
    try:
        with urllib.request.urlopen(req) as response:
            bindings = json.loads(response.read().decode()).get("results", {}).get("bindings", [])
            variables = []
            dataset_id = ""
            identifier = ""
            unique_fields = {}
            for b in bindings:
                if not dataset_id and "dataset" in b:
                    dataset_id = b["dataset"]["value"]
                if not identifier:
                    if "identifier" in b:
                        identifier = b["identifier"]["value"]
                    elif "url" in b:
                        identifier = b["url"]["value"]
                    
                name = b.get("name", {}).get("value", "")
                desc = b.get("desc", {}).get("value", "")
                col = b.get("column", {}).get("value", "")
                fileObj = b.get("fileObject", {}).get("value", "")
                unit = b.get("unit", {}).get("value", "")
                
                key = f"{name}|{col}|{fileObj}|{unit}"
                if name and key not in unique_fields:
                    v = {
                        "name": name,
                        "description": desc
                    }
                    if col: v["column"] = col
                    if fileObj: v["fileObject"] = fileObj
                    if unit: v["unit"] = unit
                    unique_fields[key] = v
                    variables.append(v)
            
            return {
                "dataset_id": dataset_id,
                "identifier": identifier,
                "variables": variables
            }
    except Exception as e:
        return {"error": str(e), "variables": []}

class GenericProcessRequest(BaseModel):
    url: str
    vision: bool = False

class RawJsonLDPayload(BaseModel):
    jsonld: dict

def extract_variables_from_croissant_data(data: dict):
    if not data:
        return {"error": "Valid JSON-LD data was not provided.", "variables": [], "files": []}

    fields = []
    files = []
    
    def extract_field_data(f_obj):
        source = f_obj.get("source") or f_obj.get("cr:source") or {}
        extract = source.get("extract") or source.get("cr:extract") or {}
        file_obj = source.get("fileObject") or source.get("cr:fileObject") or {}
        
        return {
            "name": f_obj.get("schema:name") or f_obj.get("name") or extract.get("column") or extract.get("cr:column") or "",
            "description": f_obj.get("schema:description") or f_obj.get("description") or "",
            "column": extract.get("column") or extract.get("cr:column") or "",
            "fileObject": file_obj.get("@id") or ""
        }

    def walk(obj):
        if isinstance(obj, dict):
            t = obj.get("@type", "")
            if t == "cr:Field" or t == "Field" or (isinstance(t, list) and ("cr:Field" in t or "Field" in t)):
                fields.append(extract_field_data(obj))
            elif t == "cr:FileObject" or t == "FileObject" or (isinstance(t, list) and ("cr:FileObject" in t or "FileObject" in t)):
                files.append({
                    "name": obj.get("schema:name") or obj.get("name") or obj.get("cr:name") or "",
                    "description": obj.get("schema:description") or obj.get("description") or obj.get("cr:description") or "",
                    "contentUrl": obj.get("schema:contentUrl") or obj.get("contentUrl") or obj.get("cr:contentUrl") or "",
                    "encodingFormat": obj.get("schema:encodingFormat") or obj.get("encodingFormat") or obj.get("cr:encodingFormat") or ""
                })
            elif "field" in obj and isinstance(obj["field"], list):
                for f in obj["field"]:
                    if isinstance(f, dict):
                        fields.append(extract_field_data(f))
            elif "cr:field" in obj and isinstance(obj["cr:field"], list):
                for f in obj["cr:field"]:
                    if isinstance(f, dict):
                        fields.append(extract_field_data(f))
            for k, v in obj.items():
                walk(v)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)
                
    walk(data)
    
    unique_fields = {}
    for f in fields:
        key = f"{f['name']}|{f['column']}|{f['fileObject']}"
        if f["name"] and key not in unique_fields:
            unique_fields[key] = f
            
    return {"variables": list(unique_fields.values()), "files": files}

@app.post("/variables/croissant/raw")
def get_variables_croissant_raw(payload: RawJsonLDPayload):
    return extract_variables_from_croissant_data(payload.jsonld)

@app.get("/variables/croissant")
def get_variables_croissant(url: str):
    import urllib.parse
    import urllib.request
    try:
        # Rewrite OpenML HTML URLs to OpenML Croissant API endpoints
        if "openml.org/d/" in url:
            did = url.split("openml.org/d/")[-1].split("?")[0].strip("/")
            url = f"https://www.openml.org/croissant/dataset/{did}"
        elif "openml.org/search?" in url and "id=" in url:
            parsed = urllib.parse.urlparse(url)
            qs = urllib.parse.parse_qs(parsed.query)
            if "id" in qs:
                url = f"https://www.openml.org/croissant/dataset/{qs['id'][0]}"

        req = urllib.request.Request(url, headers={"User-Agent": "curl/7.68.0"})
        data = None
        
        try:
            print(f"DEBUG: Fetching URL: {url}")
            with urllib.request.urlopen(req) as response:
                content = response.read().decode()
                print(f"DEBUG: Fetched {len(content)} bytes. Snippet: {content[:100]}")
                data = json.loads(content)
        except Exception as e:
            if "exporter=croissant" in url:
                fallback_url = url.replace("exporter=croissant", "exporter=OAI_ORE")
                try:
                    req_fb = urllib.request.Request(fallback_url, headers={"User-Agent": "curl/7.68.0"})
                    with urllib.request.urlopen(req_fb) as response_fb:
                        oai_data = json.loads(response_fb.read().decode())
                        
                    data = {
                        "@context": {
                            "@language": "en",
                            "@vocab": "https://schema.org/",
                            "cr": "http://mlcommons.org/croissant/",
                            "sc": "https://schema.org/",
                            "dct": "http://purl.org/dc/terms/"
                        },
                        "@type": "sc:Dataset",
                        "conformsTo": "http://mlcommons.org/croissant/1.0",
                        "name": "Unknown Dataset",
                        "description": "No description provided."
                    }
                    metadata = oai_data.get("ore:describes", oai_data)
                    if "title" in metadata: data["name"] = metadata["title"]
                    elif "schema:name" in metadata: data["name"] = metadata["schema:name"]
                    elif "name" in metadata: data["name"] = metadata["name"]
                except Exception as fb_e:
                    return {"error": f"Failed fallback to OAI_ORE: {str(fb_e)} (Original error: {str(e)})", "variables": []}
            else:
                return {"error": f"URL fetch failed: {str(e)}", "variables": []}
                
        if not data:
            return {"error": "URL did not return valid JSON. Ensure you are pointing to a JSON-LD file or API endpoint, not an HTML landing page.", "variables": []}

        return extract_variables_from_croissant_data(data)
    except Exception as e:
        return {"error": str(e), "variables": []}

@app.get("/variables/oai")
def get_variables_oai(url: str):
    try:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/7.68.0"})
            with urllib.request.urlopen(req) as response:
                content = response.read().decode()
                data = json.loads(content)
        except Exception:
            # Fallback to Playwright if urllib fails or WAF blocks (JSONDecodeError)
            import sys
            sys.path.append(os.path.join(os.getcwd(), 'convertors'))
            from url_to_croissant import fetch_with_playwright
            content = fetch_with_playwright(url)
            
            # WAF pages might still return HTML, we should find JSON inside it if there's any, or parse it directly
            import bs4
            soup = bs4.BeautifulSoup(content, 'html.parser')
            # Look for <pre> block containing JSON (typical for API responses viewed in browser)
            pre = soup.find('pre')
            if pre:
                content = pre.text
            try:
                data = json.loads(content)
            except json.JSONDecodeError:
                return {"error": "URL did not return valid JSON even after Playwright fallback.", "questions": [], "variables": []}
            
        questions = []
        variables = []
        
        def walk(obj):
            if isinstance(obj, dict):
                if "questionInformation:questionName" in obj:
                    questions.append({
                        "name": obj.get("questionInformation:questionName", ""),
                        "text": obj.get("questionInformation:questionText", "")
                    })
                if "variableInformation:variableName" in obj:
                    var_info = {
                        "name": obj.get("variableInformation:variableName", ""),
                        "label": obj.get("variableInformation:variableLabel", ""),
                    }
                    if "variableInformation:variableDefinition" in obj:
                        var_info["definition"] = obj.get("variableInformation:variableDefinition", "")
                    if "variableInformation:variableUnit" in obj:
                        var_info["unit"] = obj.get("variableInformation:variableUnit", "")
                    
                    variables.append(var_info)
                for k, v in obj.items():
                    walk(v)
            elif isinstance(obj, list):
                for item in obj:
                    walk(item)
                    
        walk(data)
        
        return {
            "questions": questions,
            "variables": variables
        }
    except Exception as e:
        return {"error": str(e), "questions": [], "variables": []}

# --- Ollama Gateway Endpoint ---

import random
from fastapi import Header, HTTPException, Request
from fastapi.responses import StreamingResponse
import httpx

def load_gateway_config():
    config_path = os.path.join(os.path.dirname(__file__), "gateway_config.json")
    if not os.path.exists(config_path):
        return {"api_keys": [], "ollama_endpoints": []}
    with open(config_path, "r") as f:
        return json.load(f)

@app.post("/gateway")
@app.get("/gateway")
@app.put("/gateway")
@app.delete("/gateway")
@app.post("/gateway/{path:path}")
@app.get("/gateway/{path:path}")
@app.put("/gateway/{path:path}")
@app.delete("/gateway/{path:path}")
async def ollama_gateway(request: Request, path: str = "", x_api_key: str = Header(None, alias="X-API-Key")):
    config = load_gateway_config()
    allowed_keys = config.get("api_keys", [])
    
    # Check if header matches or Authorization Bearer token matches
    auth_header = request.headers.get("Authorization")
    is_authorized = False
    
    if x_api_key in allowed_keys:
        is_authorized = True
    elif auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ")[1]
        if token in allowed_keys:
            is_authorized = True
            
    if not is_authorized:
        raise HTTPException(status_code=401, detail="Unauthorized: Invalid API Key")
        
    endpoints = config.get("ollama_endpoints", [])
    if not endpoints:
        raise HTTPException(status_code=500, detail="Gateway Error: No backend Ollama endpoints configured")
        
    # Simple load balancing: select a random endpoint
    backend_url = random.choice(endpoints)
    # Ensure URL formatting is correct
    if backend_url.endswith("/"):
        backend_url = backend_url[:-1]
        
    target_url = f"{backend_url}/{path}" if path else backend_url
    
    # Forward the request
    client = httpx.AsyncClient()
    
    req_body = await request.body()
    
    # Exclude headers that should not be forwarded
    headers = dict(request.headers)
    headers.pop("host", None)
    headers.pop("content-length", None)
    
    try:
        req = client.build_request(
            method=request.method,
            url=target_url,
            headers=headers,
            content=req_body,
            params=request.query_params
        )
        
        # Transparently proxy the response back to the client (supports streaming)
        response = await client.send(req, stream=True)
        return StreamingResponse(
            response.aiter_raw(),
            status_code=response.status_code,
            headers=dict(response.headers),
            background=client.aclose
        )
    except Exception as e:
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"Bad Gateway: Error communicating with backend ({str(e)})")

@app.get("/annotations/{es_id}")
async def proxy_collection_annotations_page(es_id: str, request: Request):
    import httpx
    from fastapi import Response
    headers = {}
    for h in ("cookie", "user-agent", "accept"):
        if h in request.headers:
            headers[h] = request.headers[h]
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(f"http://mcp:7070/annotations/{es_id}", headers=headers)
        return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "text/html"))

@app.get("/collections/{es_id}")
async def view_collections(es_id: str, request: Request):
    import httpx
    from fastapi import Response, HTTPException
    
    headers = dict(request.headers)
    headers.pop("host", None)
    
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(f"http://mcp:7070/collections/{es_id}", headers=headers)
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "text/html"))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

@app.get("/collectionsindex")
async def view_collections_index(request: Request):
    import httpx
    from fastapi import Response, HTTPException
    
    headers = dict(request.headers)
    headers.pop("host", None)
    
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(f"http://mcp:7070/collectionsindex", headers=headers)
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "text/html"))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

@app.get("/variableindex")
async def view_variables_index(request: Request):
    import httpx
    from fastapi import Response, HTTPException
    
    headers = dict(request.headers)
    headers.pop("host", None)
    
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(f"http://mcp:7070/variableindex", headers=headers)
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "text/html"))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

@app.get("/validate")
async def view_validate(request: Request):
    import httpx
    from fastapi import Response, HTTPException
    
    headers = dict(request.headers)
    headers.pop("host", None)
    
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(f"http://mcp:7070/validate", headers=headers, params=dict(request.query_params))
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "text/html"))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

@app.api_route("/api/validate", methods=["GET", "POST"])
async def api_validate_proxy(request: Request):
    import httpx
    from fastapi import Response, HTTPException
    
    headers = dict(request.headers)
    headers.pop("host", None)
    
    body = await request.body()
    
    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            resp = await client.request(
                request.method,
                f"http://mcp:7070/api/validate",
                headers=headers,
                params=dict(request.query_params),
                content=body
            )
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

@app.api_route("/api/variables/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def api_variables_proxy(path: str, request: Request):
    import httpx
    from fastapi import Response, HTTPException
    headers = dict(request.headers)
    headers.pop("host", None)
    body = await request.body()
    async with httpx.AsyncClient(timeout=180.0) as client:
        try:
            resp = await client.request(
                request.method,
                f"http://mcp:7070/api/variables/{path}",
                headers=headers,
                params=dict(request.query_params),
                content=body
            )
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

@app.api_route("/api/variableindex/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def api_variableindex_proxy(path: str, request: Request):
    import httpx
    from fastapi import Response, HTTPException
    headers = dict(request.headers)
    headers.pop("host", None)
    body = await request.body()
    async with httpx.AsyncClient(timeout=180.0) as client:
        try:
            resp = await client.request(
                request.method,
                f"http://mcp:7070/api/variableindex/{path}",
                headers=headers,
                params=dict(request.query_params),
                content=body
            )
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/collections/{col_id}/dataverse/diff")
async def api_collection_dataverse_diff(
    col_id: str,
    request: Request,
    recursive: bool = True,
    parent: str = "root",
    dataverse_url: str = "",
    dataverse_token: str = "",
):
    """Compare a Semantic Croissant collection (and subcollections) against Dataverse."""
    import asyncio
    from fastapi import HTTPException
    from convertors.dataverse import (
        DataverseClient,
        diff_collection_with_dataverse,
        fetch_collection,
        load_config,
    )

    cfg = load_config()
    dv_url = (dataverse_url or request.headers.get("X-Dataverse-Url") or cfg.get("DATAVERSE") or "").strip()
    dv_token = (dataverse_token or request.headers.get("X-Dataverse-Token") or cfg.get("DATAVERSE_TOKEN") or "").strip()
    if not dv_url or not dv_token:
        raise HTTPException(status_code=400, detail="DATAVERSE_URL and DATAVERSE_TOKEN are required")

    base_url = "http://mcp:7070" if os.path.exists("/.dockerenv") else str(request.base_url).rstrip("/")

    def _run():
        collection = fetch_collection(base_url, col_id)
        client = DataverseClient(dv_url, dv_token)
        return diff_collection_with_dataverse(
            client=client,
            base_url=base_url,
            collection=collection,
            parent_alias=parent,
            recursive=recursive,
        )

    try:
        return await asyncio.to_thread(_run)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Dataverse diff failed: {e}")


@app.post("/api/collections/{col_id}/dataverse/publish")
async def api_collection_dataverse_publish(
    col_id: str,
    request: Request,
    recursive: bool = True,
    parent: str = "root",
):
    """Sync and publish a Semantic Croissant collection (and subcollections) to Dataverse."""
    import asyncio
    import contextlib
    import io
    from fastapi import HTTPException
    from convertors.dataverse import (
        DataverseClient,
        diff_collection_with_dataverse,
        fetch_collection,
        load_config,
        sync_collection_to_dataverse,
    )

    body_data = {}
    try:
        body_data = await request.json()
    except Exception:
        body_data = {}

    cfg = load_config()
    dv_url = (
        body_data.get("dataverse_url")
        or request.headers.get("X-Dataverse-Url")
        or cfg.get("DATAVERSE")
        or ""
    ).strip()
    dv_token = (
        body_data.get("dataverse_token")
        or request.headers.get("X-Dataverse-Token")
        or cfg.get("DATAVERSE_TOKEN")
        or ""
    ).strip()
    if not dv_url or not dv_token:
        raise HTTPException(status_code=400, detail="DATAVERSE_URL and DATAVERSE_TOKEN are required")

    contact_email = cfg.get("DATAVERSE_CONTACT_EMAIL", "info@codata.org")
    affiliation = cfg.get("DATAVERSE_AFFILIATION", "ClimateAdapt4EOSC")
    base_url = "http://mcp:7070" if os.path.exists("/.dockerenv") else str(request.base_url).rstrip("/")

    def _run():
        collection = fetch_collection(base_url, col_id)
        client = DataverseClient(dv_url, dv_token)
        log_buf = io.StringIO()
        with contextlib.redirect_stdout(log_buf):
            sync_collection_to_dataverse(
                client=client,
                base_url=base_url,
                collection=collection,
                parent_alias=parent,
                contact_email=contact_email,
                affiliation=affiliation,
                recursive=recursive,
                publish_collections=True,
                publish_datasets=True,
                dry_run=False,
            )
        after_diff = diff_collection_with_dataverse(
            client=client,
            base_url=base_url,
            collection=collection,
            parent_alias=parent,
            recursive=recursive,
        )
        return {
            "status": "success",
            "log": log_buf.getvalue(),
            "diff": after_diff,
        }

    try:
        return await asyncio.to_thread(_run)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Dataverse publish failed: {e}")


@app.api_route("/api/collections/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def api_collections_sub_proxy(path: str, request: Request):
    import httpx
    from fastapi import Response, HTTPException
    headers = dict(request.headers)
    headers.pop("host", None)
    body = await request.body()
    async with httpx.AsyncClient(timeout=180.0) as client:
        try:
            resp = await client.request(
                request.method,
                f"http://mcp:7070/api/collections/{path}",
                headers=headers,
                params=dict(request.query_params),
                content=body
            )
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

@app.api_route("/api/collections", methods=["GET", "POST"])
async def api_collections_proxy(request: Request):
    import httpx
    from fastapi import Response, HTTPException
    headers = dict(request.headers)
    headers.pop("host", None)
    body = await request.body()
    async with httpx.AsyncClient(timeout=180.0) as client:
        try:
            resp = await client.request(
                request.method,
                f"http://mcp:7070/api/collections",
                headers=headers,
                params=dict(request.query_params),
                content=body
            )
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

@app.api_route("/spatial-query", methods=["POST", "GET"])
@app.api_route("/api/spatial-query", methods=["POST", "GET"])
async def proxy_spatial_query(request: Request):
    """Proxy spatial queries to palefire-api."""
    import httpx
    from fastapi import Response, HTTPException
    headers = dict(request.headers)
    headers.pop("host", None)
    body = await request.body()
    
    palefire_url = os.environ.get("PALEFIRE_API_URL", "http://palefire-api:8000/spatial-query")
    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            resp = await client.request(
                request.method,
                palefire_url,
                headers=headers,
                params=dict(request.query_params),
                content=body
            )
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Failed to reach Palefire spatial query service: {str(e)}")


@app.api_route("/api/geoid", methods=["POST", "GET"])
@app.api_route("/geoid", methods=["POST", "GET"])
async def proxy_geoid(request: Request):
    """Proxy geoid reverse geocode and docid search queries to palefire-api."""
    import httpx
    from fastapi import Response, HTTPException
    headers = dict(request.headers)
    headers.pop("host", None)
    body = await request.body()
    
    palefire_base = os.environ.get("PALEFIRE_SERVER_URL", "http://palefire-api:8000")
    geoid_url = f"{palefire_base.rstrip('/')}/api/geoid"
    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            resp = await client.request(
                request.method,
                geoid_url,
                headers=headers,
                params=dict(request.query_params),
                content=body
            )
            return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Failed to reach Palefire GeoID service: {str(e)}")





