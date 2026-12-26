"""Last-file storage for datasets (track SV).

Extracted verbatim from dataset_crud.py: storing the most
recent file text on the dataset row and reading it back.
dataset_crud re-exports both names, and datasets and store
re-export them onward, so existing callers are unchanged.
The connection factory bound here is the same dbconn.connect
object dataset_crud binds, so identity holds at every hop.
Patch dataset_last_csv for these bodies; rebinding the
re-exported names on dataset_crud, datasets, or store
replaces only those facade attributes.
"""

import dbconn
import engine

_connect = dbconn.connect


def set_last_csv(db_path, dataset_id, text, filename):
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE datasets SET last_csv_text = ?, last_filename = ? WHERE id = ?",
            (text, engine.shorten(filename, engine.MAX_FILENAME), dataset_id),
        )


def get_last_csv(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT last_csv_text, last_filename FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        if not row or row["last_csv_text"] is None:
            return None
        return {"text": row["last_csv_text"], "filename": row["last_filename"]}
