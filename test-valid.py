import base64
import io
import json
import httpx
from PIL import Image

image = Image.open("subject.png").convert("RGB")
image.thumbnail((224, 224))
buffer = io.BytesIO()
image.save(buffer, format="JPEG", quality=80)
encoded = base64.b64encode(buffer.getvalue()).decode()

payload = {
    "model": "d1-2b",
    "state": "",
    "images": [f"data:image/jpeg;base64,{encoded}"],
    "questions": {
        "valid": {
            "type": "choice",
            "instructions": "Is this a readable, clear, real photograph?",
            "criteria": {"yes": "Readable photograph", "no": "Blank, corrupt, or unreadable"},
        },
        "usability": {
            "type": "score",
            "instructions": "Rate visibility, sharpness, and usable content.",
            "criteria": ["Unusable", "Poor visibility", "Usable", "Very clear"],
        },
        "people_count_match": {
            "type": "choice",
            "instructions": "Count the visible people carefully. Are there EXACTLY 1 people (not fewer or more)?",
            "criteria": {"yes": "Exactly 1 person", "no": "Wrong number of people"},
        },
        "full_body_visible": {
            "type": "choice",
            "instructions": "For EVERY person, is the complete body visible from top of head to both feet, without cropping or occlusion?",
            "criteria": {"yes": "Every person fully visible head to feet", "no": "At least one person cropped or obscured"},
        },
    },
}

response = httpx.post(
    "http://10.0.40.2:8000/v1/systemone",
    json=payload,
    timeout=300,
)
print("HTTP", response.status_code)
print(json.dumps(response.json(), indent=2, ensure_ascii=False))
