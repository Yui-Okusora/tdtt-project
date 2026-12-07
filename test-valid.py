import base64
import io
import json
import httpx
from PIL import Image

subj_image = Image.open("subject.png").convert("RGB")
subj_image.thumbnail((512, 512))
subj_buffer = io.BytesIO()
subj_image.save(subj_buffer, format="JPEG", quality=85)
subj_b64 = base64.b64encode(subj_buffer.getvalue()).decode()

bg_image = Image.open("bg1.jpg").convert("RGB")
bg_image.thumbnail((512, 512))
bg_buffer = io.BytesIO()
bg_image.save(bg_buffer, format="JPEG", quality=85)
bg_b64 = base64.b64encode(bg_buffer.getvalue()).decode()

payload = {
    "model": "d1-2b",
    "state": {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Image 1 (background scene):"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{bg_b64}"}},
                    {"type": "text", "text": "Image 2 (subject reference):"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{subj_b64}"}},
                ],
            }
        ]
    },
    "questions": {
        "bg_valid": {
            "type": "choice",
            "instructions": "Is Image 1 a valid, uncorrupted photograph?",
            "criteria": {
                "yes": "Valid, uncorrupted photograph",
                "no": "Corrupted, blank, or invalid image",
            },
        },
        "subj_valid": {
            "type": "choice",
            "instructions": "Is Image 2 a valid, uncorrupted photograph?",
            "criteria": {
                "yes": "Valid, uncorrupted photograph",
                "no": "Corrupted, blank, or invalid image",
            },
        },
        "bg_usability": {
            "type": "score",
            "instructions": "Rate how usable Image 1 is as a background scene for placing a person.",
            "criteria": [
                "Unusable, corrupted, or no space for a subject",
                "Cluttered or poor lighting",
                "Usable background with clear floor or surface space",
                "Clean scene with ideal lighting and placement space",
            ],
        },
        "subject_usability": {
            "type": "score",
            "instructions": "Rate how clear and usable Image 2 is as a subject reference.",
            "criteria": [
                "No visible person or corrupted image",
                "Severely occluded or blurry",
                "Clear person with minor issues",
                "Sharp, unobstructed view of face and outfit",
            ],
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
