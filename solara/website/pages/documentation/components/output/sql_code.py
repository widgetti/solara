"""
# SqlCode
"""

import os
import sqlite3
import threading
from typing import Optional, cast

import pandas as pd

try:
    import vaex.datasets
except ImportError:
    vaex = None

import solara
from solara.website.utils import apidoc

if vaex is not None:
    df_iris = vaex.datasets.iris().to_pandas_df()
    df_titanic = vaex.datasets.titanic().to_pandas_df()

    def create_db():
        # Several processes can import this at the same time (e.g. the pytest-xdist
        # workers). Build the database in a file of our own and rename it, so the others
        # never see a missing or empty table.
        tmp = f"{filename}.{os.getpid()}.tmp"
        conn = sqlite3.connect(tmp)
        df_iris.to_sql("iris", conn, if_exists="replace", index=False)
        df_titanic.to_sql("titanic", conn, if_exists="replace", index=False)
        conn.close()
        try:
            os.replace(tmp, filename)
        except PermissionError:
            # Windows cannot replace a file another process has open; that file was made
            # the same way, so it is complete
            os.remove(tmp)
            if not os.path.exists(filename):
                raise

    filename = "solara-sql.db"
    if not os.path.exists(filename):
        create_db()

    conn = sqlite3.connect(filename)
    conn.row_factory = sqlite3.Row
    table_names = [k[0] for k in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
    table_hints = {table_name: conn.execute(f"SELECT * from {table_name} LIMIT 1").fetchone().keys() for table_name in table_names}


@solara.component
def Page():
    if vaex is None:
        return solara.Error("Vaex is not installed, run pip install vaex-core vaex-hdf5")
    query, set_query = solara.use_state("SELECT * from titanic")  # noqa: SH101
    query_executed, set_query_executed = solara.use_state(cast(Optional[str], None))  # noqa: SH101

    def run_query(cancel: threading.Event) -> pd.DataFrame:
        if not query_executed:
            return
        conn = sqlite3.connect(filename)
        cursor = conn.cursor()
        cursor.execute(query_executed)

        df = pd.DataFrame(cursor.fetchall(), columns=[k[0] for k in cursor.description])
        return df

    result: solara.Result[pd.DataFrame] = solara.use_thread(run_query, dependencies=[query_executed])  # noqa: SH101

    solara.SqlCode(query=query, tables=table_hints, on_query=set_query)
    enable_execute = (query != query_executed) or result.error is not None

    def execute():
        set_query_executed(query)
        if query == query_executed and result.error:
            result.retry()  # type: ignore

    solara.Button("Execute", on_click=execute, disabled=not enable_execute)
    if result.error:
        solara.Error(f"Ooops {result.error}")
    elif not query:
        solara.Info("No query")

    elif result.value is not None:
        solara.Markdown(f"Result for query: `{query_executed}`", unsafe_allow_html=False)
        df = result.value
        solara.DataFrame(df)
    elif query_executed is not None:
        with solara.Div():
            solara.Text("Loading data...")
            solara.v.ProgressCircular(indeterminate=True, class_="solara-progress")


__doc__ += apidoc(solara.SqlCode.f)  # type: ignore
