"""Image search: pictures are found by what they show, with the same permissions and deletion as text."""
import io

import pytest
from PIL import Image, ImageDraw

from app import vectorstore
from app.config import settings
from app.parsing import VISUAL_ONLY


def picture(shape: str, colour: str) -> bytes:
    im = Image.new("RGB", (320, 320), "white")
    d = ImageDraw.Draw(im)
    (d.ellipse if shape == "circle" else d.rectangle)([60, 60, 260, 260], fill=colour)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


@pytest.fixture
def visual(monkeypatch):
    monkeypatch.setattr(settings, "visual_search", True)


def test_picture_without_text_needs_image_search(admin):
    r = admin.upload("plain-shape.png", picture("circle", "green"))
    assert admin.get(f"/documents/{r.json()['document_id']}").json()["status"] == "failed"


def test_pictures_are_found_by_what_they_show(admin, visual):
    red = admin.upload("shape-a.png", picture("circle", "red")).json()["document_id"]
    blue = admin.upload("shape-b.png", picture("square", "blue")).json()["document_id"]
    d = admin.get(f"/documents/{red}").json()
    assert d["status"] == "ready" and d["meta"]["pictures"] == 1
    out = admin.post("/search/explore", json={"query": "a red circle"}).json()
    assert out["images"][0]["doc_id"] == red and out["images"][0]["text"] == ""
    assert admin.post("/search/explore", json={"query": "a blue square"}).json()["images"][0]["doc_id"] == blue
    # a picture without words is shown, never ranked as text or handed to the model
    assert all(VISUAL_ONLY not in x["text"] for stage in out["stages"].values() for x in stage) and VISUAL_ONLY not in str(out["final"])
    by_image = admin.post("/search/image", files={"file": ("q.png", picture("circle", "red"))}).json()["images"]
    assert by_image[0]["doc_id"] == red and by_image[0]["score"] > 0.95
    assert admin.get(f"/documents/{red}/pages/1").headers["content-type"] == "image/png"  # the picture itself, for the citation
    for doc in (red, blue):
        assert admin.delete(f"/documents/{doc}").status_code == 200
        assert vectorstore.count(1, doc) == 0  # count covers the image collection
    assert not [i for i in admin.post("/search/explore", json={"query": "a red circle"}).json()["images"] if i["doc_id"] in (red, blue)]


def test_pictures_follow_document_permissions(admin, people, outsider, visual):
    hr, viewer = people
    doc = hr.upload("hr-shape.png", picture("circle", "red"), visibility="department").json()["document_id"]
    assert hr.post("/search/explore", json={"query": "a red circle"}).json()["images"][0]["doc_id"] == doc
    for other in (viewer, outsider):
        assert not other.post("/search/explore", json={"query": "a red circle"}).json()["images"]
        assert not other.post("/search/image", files={"file": ("q.png", picture("circle", "red"))}).json()["images"]
    # opening it up reaches the image index, not only the text index
    assert hr.patch(f"/documents/{doc}", json={"visibility": "org"}).status_code == 200
    assert viewer.post("/search/explore", json={"query": "a red circle"}).json()["images"][0]["doc_id"] == doc
    assert not outsider.post("/search/explore", json={"query": "a red circle"}).json()["images"]
    hr.delete(f"/documents/{doc}")


def test_search_by_image_is_off_without_the_setting(admin):
    assert admin.post("/search/image", files={"file": ("q.png", picture("circle", "red"))}).status_code == 404
