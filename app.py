import os
import re
import requests
from bs4 import BeautifulSoup
from flask import Flask, jsonify

app = Flask(__name__)

@app.route("/api/cars")
def cars():
    try:
                url = "https://wap.che168.com/carlist/dazhong/tanyue/"
        response = requests.get(url, timeout=25)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        result = []
        for a in soup.find_all("a", href=True):
            text = a.get_text(" ", strip=True)
            if "探岳" not in text:
                continue
            result.append({
                "title": text.replace("大众", "Volkswagen").replace("探岳", "Tayron"),
                "url": requests.compat.urljoin(url, a["href"])
            })
        return jsonify({"cars": result})
    except Exception as e:
        return jsonify({"error": str(e)}), 502

@app.route("/")
def index():
    return app.send_static_file("index.html")

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8080))
    )
