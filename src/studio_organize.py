"""Private per-workspace link metadata. Never modifies redirects."""
import re
import sqlite3
import unicodedata
from http import HTTPStatus

MAX_FOLDERS = 100
MAX_TAGS = 12
MAX_NOTE = 2000
MAX_LIMIT = 50
SLUG = re.compile(r"[A-Za-z0-9_-]{3,64}\Z")
INT = re.compile(r"[0-9]{1,19}\Z")
MAX_INT = 2**63 - 1


def init(conn):
    # Caller initializes base links/workspaces first. No implicit commit.
    for sql in (
        """CREATE TABLE IF NOT EXISTS studio_folders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL,
            name TEXT NOT NULL, name_key TEXT NOT NULL,
            UNIQUE(workspace_id,name_key), UNIQUE(workspace_id,id),
            FOREIGN KEY(workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
        )""",
        """CREATE TABLE IF NOT EXISTS studio_link_metadata (
            workspace_id TEXT NOT NULL, link_id INTEGER NOT NULL,
            folder_id INTEGER, note TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(workspace_id,link_id),
            FOREIGN KEY(link_id) REFERENCES links(id) ON DELETE CASCADE,
            FOREIGN KEY(workspace_id,folder_id) REFERENCES studio_folders(workspace_id,id)
        )""",
        """CREATE TABLE IF NOT EXISTS studio_link_tags (
            workspace_id TEXT NOT NULL, link_id INTEGER NOT NULL,
            tag TEXT NOT NULL, tag_key TEXT NOT NULL,
            PRIMARY KEY(workspace_id,link_id,tag_key),
            FOREIGN KEY(workspace_id,link_id)
                REFERENCES studio_link_metadata(workspace_id,link_id) ON DELETE CASCADE
        )""",
        "CREATE INDEX IF NOT EXISTS idx_studio_meta_folder ON studio_link_metadata(workspace_id,folder_id)",
        "CREATE INDEX IF NOT EXISTS idx_studio_tags_key ON studio_link_tags(workspace_id,tag_key,link_id)",
    ):
        conn.execute(sql)


def fold(s):
    return unicodedata.normalize("NFKC", s or "").casefold()


def text(value, maximum, *, empty=False, multiline=False):
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError()
    value = value.replace("\r\n", "\n").replace("\r", "\n") if multiline else value.strip()
    if not empty and not value.strip():
        raise ValueError()
    for c in value:
        if unicodedata.category(c) in {"Cc", "Cs"} and not (multiline and c in "\n\t"):
            raise ValueError()
    return value


def positive(value):
    if isinstance(value, str) and INT.fullmatch(value):
        value = int(value)
    if type(value) is not int or not 1 <= value <= MAX_INT:
        raise ValueError()
    return value


def error(status, code):
    return status, {"error": code}


def exact(body, keys):
    if not isinstance(body, dict) or set(body) != set(keys):
        raise ValueError()


def metadata(conn, workspace, row):
    tags = conn.execute(
        """SELECT tag FROM studio_link_tags WHERE workspace_id=? AND link_id=?
           ORDER BY tag_key LIMIT ?""", (workspace, row["id"], MAX_TAGS)
    ).fetchall()
    return {
        "id": row["id"], "slug": row["slug"],
        "destination_preview": row["destination_preview"],
        "destination_truncated": bool(row["destination_truncated"]),
        "is_active": bool(row["is_active"]), "folder_id": row["folder_id"],
        "note": row["note"] or "", "tags": [tag["tag"] for tag in tags],
    }


def list_links(conn, workspace, query):
    def one(name, default=""):
        values = query.get(name)
        if values is None:
            return default
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], str):
            raise ValueError()
        return values[0]

    if set(query) - {"limit", "before", "q", "folder", "tag"}:
        raise ValueError()
    limit = positive(one("limit", "20"))
    if limit > MAX_LIMIT:
        raise ValueError()
    where = ["l.workspace_id=?"]
    values = [workspace]
    before = one("before")
    if before:
        where.append("l.id<?")
        values.append(positive(before))
    folder = one("folder")
    if folder == "none":
        where.append("m.folder_id IS NULL")
    elif folder:
        folder_id = positive(folder)
        if not conn.execute("SELECT 1 FROM studio_folders WHERE workspace_id=? AND id=?", (workspace, folder_id)).fetchone():
            return error(HTTPStatus.NOT_FOUND, "folder_not_found")
        where.append("m.folder_id=?")
        values.append(folder_id)
    tag = text(one("tag"), 32, empty=True)
    if tag:
        where.append("""EXISTS(SELECT 1 FROM studio_link_tags t
                         WHERE t.workspace_id=l.workspace_id AND t.link_id=l.id AND t.tag_key=?)""")
        values.append(fold(tag))
    q = text(one("q"), 160, empty=True)
    if q:
        # Unicode case folding and literal substring matching (no SQL wildcard semantics).
        conn.create_function("studio_organize_fold", 1, fold, deterministic=True)
        where.append("""(
            instr(studio_organize_fold(l.slug),?)>0 OR
            instr(studio_organize_fold(substr(l.destination_url,1,4096)),?)>0 OR
            instr(studio_organize_fold(m.note),?)>0 OR
            instr(studio_organize_fold(f.name),?)>0 OR
            EXISTS(SELECT 1 FROM studio_link_tags t WHERE t.workspace_id=l.workspace_id
                   AND t.link_id=l.id AND instr(t.tag_key,?)>0)
        )""")
        values.extend([fold(q)] * 5)
    rows = conn.execute(
        """SELECT l.id,l.slug,substr(l.destination_url,1,4096) destination_preview,
                  length(l.destination_url)>4096 destination_truncated,l.is_active,
                  m.folder_id,m.note
           FROM links l
           LEFT JOIN studio_link_metadata m ON m.workspace_id=l.workspace_id AND m.link_id=l.id
           LEFT JOIN studio_folders f ON f.workspace_id=l.workspace_id AND f.id=m.folder_id
           WHERE """ + " AND ".join(where) + " ORDER BY l.id DESC LIMIT ?", (*values,limit+1)
    ).fetchall()
    folders = conn.execute(
        "SELECT id,name FROM studio_folders WHERE workspace_id=? ORDER BY name_key,id LIMIT ?",
        (workspace,MAX_FOLDERS)
    ).fetchall()
    return HTTPStatus.OK, {
        "folders": [dict(row) for row in folders],
        "links": [metadata(conn,workspace,row) for row in rows[:limit]],
        "next_before": rows[limit-1]["id"] if len(rows)>limit else None,
    }


def handle(conn, ctx, method, parts, query, body, environ, config):
    """Dispatcher owns transactions; failed writes are reported as 4xx."""
    scope = "links:read" if method == "GET" else "links:write"
    if not ctx or not isinstance(ctx.get("workspace_id"), str):
        return error(HTTPStatus.FORBIDDEN, "forbidden")
    scopes = ctx.get("scopes") or set()
    if "*" not in scopes and scope not in scopes:
        return error(HTTPStatus.FORBIDDEN, "forbidden")
    workspace = ctx["workspace_id"]
    # Base DB uses sqlite3.Row. Do not change caller connection settings.
    try:
        if method == "GET" and not parts:
            return list_links(conn, workspace, query)
        if query:
            return error(HTTPStatus.BAD_REQUEST, "invalid_query")
        if parts == ["folders"] and method == "POST":
            exact(body, {"name"})
            name = text(body["name"], 80)
            if conn.execute("SELECT COUNT(*) FROM studio_folders WHERE workspace_id=?", (workspace,)).fetchone()[0] >= MAX_FOLDERS:
                return error(HTTPStatus.CONFLICT, "folder_limit")
            try:
                cur = conn.execute("INSERT INTO studio_folders(workspace_id,name,name_key) VALUES(?,?,?)",
                                   (workspace,name,fold(name)))
            except sqlite3.IntegrityError:
                return error(HTTPStatus.CONFLICT, "folder_conflict")
            return HTTPStatus.CREATED, {"id":cur.lastrowid,"name":name}
        if len(parts)==2 and parts[0]=="folders" and method in {"PATCH","DELETE"}:
            folder_id = positive(parts[1])
            folder = conn.execute("SELECT id FROM studio_folders WHERE workspace_id=? AND id=?", (workspace,folder_id)).fetchone()
            if not folder:
                return error(HTTPStatus.NOT_FOUND,"folder_not_found")
            if method == "PATCH":
                exact(body,{"name"})
                name = text(body["name"],80)
                try:
                    conn.execute("UPDATE studio_folders SET name=?,name_key=? WHERE workspace_id=? AND id=?",
                                 (name,fold(name),workspace,folder_id))
                except sqlite3.IntegrityError:
                    return error(HTTPStatus.CONFLICT,"folder_conflict")
                return HTTPStatus.OK,{"id":folder_id,"name":name}
            if body not in (None,{}):
                raise ValueError()
            if conn.execute("SELECT 1 FROM studio_link_metadata WHERE workspace_id=? AND folder_id=? LIMIT 1", (workspace,folder_id)).fetchone():
                return error(HTTPStatus.CONFLICT,"folder_not_empty")
            conn.execute("DELETE FROM studio_folders WHERE workspace_id=? AND id=?", (workspace,folder_id))
            return HTTPStatus.OK,{"deleted":True}
        if len(parts)==2 and parts[0]=="links" and method in {"PUT","PATCH"}:
            if not SLUG.fullmatch(parts[1]):
                raise ValueError()
            exact(body,{"folder_id","tags","note"})
            link = conn.execute("SELECT id FROM links WHERE workspace_id=? AND slug=?", (workspace,parts[1])).fetchone()
            if not link:
                return error(HTTPStatus.NOT_FOUND,"not_found")
            folder_id = body["folder_id"]
            if folder_id is not None:
                if type(folder_id) is not int:
                    raise ValueError()
                folder_id = positive(folder_id)
                if not conn.execute("SELECT 1 FROM studio_folders WHERE workspace_id=? AND id=?", (workspace,folder_id)).fetchone():
                    return error(HTTPStatus.NOT_FOUND,"folder_not_found")
            note = text(body["note"],MAX_NOTE,empty=True,multiline=True)
            tags = body["tags"]
            if not isinstance(tags,list) or len(tags)>MAX_TAGS:
                raise ValueError()
            tags = [text(tag,32) for tag in tags]
            keys = [fold(tag) for tag in tags]
            if len(set(keys)) != len(keys):
                return error(HTTPStatus.BAD_REQUEST,"duplicate_tags")
            link_id = link["id"]
            conn.execute("""INSERT INTO studio_link_metadata(workspace_id,link_id,folder_id,note)
                            VALUES(?,?,?,?) ON CONFLICT(workspace_id,link_id)
                            DO UPDATE SET folder_id=excluded.folder_id,note=excluded.note""",
                         (workspace,link_id,folder_id,note))
            conn.execute("DELETE FROM studio_link_tags WHERE workspace_id=? AND link_id=?", (workspace,link_id))
            conn.executemany("INSERT INTO studio_link_tags(workspace_id,link_id,tag,tag_key) VALUES(?,?,?,?)",
                             [(workspace,link_id,tag,key) for tag,key in zip(tags,keys)])
            return HTTPStatus.OK,{"slug":parts[1],"folder_id":folder_id,"note":note,"tags":tags}
        return error(HTTPStatus.NOT_FOUND,"not_found")
    except (ValueError,TypeError,OverflowError,UnicodeError):
        return error(HTTPStatus.BAD_REQUEST,"invalid_payload")
