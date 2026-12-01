from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined


def test_template():
    sql_dir = Path(__file__).resolve().parents[1] / "src" / "dao" / "sql"
    env = Environment(loader=FileSystemLoader(sql_dir), undefined=StrictUndefined)
    sql = " ".join(env.get_template("embedding_search.sql.j2").render().split())

    assert "embedding.embedding_vector <=> CAST(:query_embedding AS vector)" in sql
    assert "WHERE collection_id = CAST(:collection_id AS uuid)" in sql
    assert "WHERE similarity <= :vector_score_threshold" in sql
    assert "ORDER BY similarity asc LIMIT :top_n" in sql


if __name__ == "__main__":
    test_template()
