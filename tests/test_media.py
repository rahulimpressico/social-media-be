import io
from tests.conftest import invite_member, setup_ws

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 100


def upload(client, h, wid, data=PNG, name="a.png", **form):
    return client.post(f"/api/v1/workspaces/{wid}/media", headers=h, files={"file": (name, io.BytesIO(data))}, data=form)


# ---------- media ----------
def test_upload_validates_by_content_not_name(client):
    h, wid = setup_ws(client)
    assert upload(client, h, wid).status_code == 201
    assert upload(client, h, wid, MP4, "clip.mp4").json()["mime"] == "video/mp4"
    r = upload(client, h, wid, b"<script>alert(1)</script>", "evil.png")  # right extension, wrong bytes
    assert r.status_code == 415
    assert upload(client, h, wid, PNG + b"0" * (10 * 1024 * 1024), "big.png").status_code == 413


def test_media_signed_url_search_tags_folders(client):
    h, wid = setup_ws(client)
    a = upload(client, h, wid, name="Summer Launch.png").json()
    assert client.get(a["url"]).content == PNG  # no bearer needed, signature authorizes
    assert client.get(a["url"].split("sig=")[0] + "sig=bad").status_code == 404
    f = client.post(f"/api/v1/workspaces/{wid}/media/folders", headers=h, json={"name": "Campaigns"}).json()
    client.patch(f"/api/v1/workspaces/{wid}/media/{a['id']}", headers=h, json={"tags": ["Promo", "summer"], "folder_id": f["id"]})
    q = lambda **p: client.get(f"/api/v1/workspaces/{wid}/media", headers=h, params=p).json()  # noqa: E731
    assert q(q="launch")["total"] == 1 and q(q="promo")["total"] == 1 and q(q="nothing")["total"] == 0
    assert q(folder_id=f["id"])["total"] == 1 and q(kind="video")["total"] == 0


def test_media_isolation_and_permissions(client):
    h, wid = setup_ws(client)
    a = upload(client, h, wid).json()
    h2, wid2 = setup_ws(client, "o@x.com")
    assert client.delete(f"/api/v1/workspaces/{wid2}/media/{a['id']}", headers=h2).status_code == 404
    viewer = invite_member(client, h, wid, "v@x.com", "viewer")
    assert upload(client, viewer, wid).status_code == 403
    assert client.get(f"/api/v1/workspaces/{wid}/media", headers=viewer).status_code == 200
