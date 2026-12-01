"""Optional single-user laptop persistence; never enable on public/multiuser demos."""
from contextlib import closing
import sqlite3,json
from pathlib import Path
class LocalStore:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db: db.execute('CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
    def load(self):
        with closing(sqlite3.connect(self.path)) as db, db: rows=db.execute('SELECT payload FROM records ORDER BY rowid DESC').fetchall()
        return [json.loads(x[0]) for x in rows]
    def put(self,r):
        with closing(sqlite3.connect(self.path)) as db, db: db.execute('INSERT INTO records VALUES (?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',(r['id'],json.dumps(r)))
    def delete(self,id):
        with closing(sqlite3.connect(self.path)) as db, db: db.execute('DELETE FROM records WHERE id=?',(id,))
    def clear(self):
        with closing(sqlite3.connect(self.path)) as db, db: db.execute('DELETE FROM records')
