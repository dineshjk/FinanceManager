# -*- coding: utf-8 -*-
# StockMan/test_api.py
"""
External API Diagnostic & Connectivity Testing Utility.

This diagnostic CLI tool checks that a Google Gemini API key is configured via
`StockMan.ai_analyzer.get_api_key` and queries `google.generativeai.list_models()`
to display Gemini models supporting `generateContent`.

Key Responsibilities:
    • API Key Verification: Retrieves the configured Gemini API key via `get_api_key()`.
    • Model Discovery Probe: Lists available Gemini models supporting content generation.
"""

import google.generativeai as genai
from Shared.local_settings import get_local_config_dir
from StockMan.ai_analyzer import get_api_key

API_KEY = get_api_key()

if __name__ == "__main__":
    if not API_KEY:
        print(
            "Error: No Gemini API Key found. Please add it to 'api_key.txt' in "
            f"'{get_local_config_dir()}' or set GEMINI_API_KEY."
        )
        exit(1)

    print("Contacting Google Servers...")
    genai.configure(api_key=API_KEY)

    print("\nModels available for your API Key:")
    try:
        # This is the "Call ListModels" command the error mentioned
        for model in genai.list_models():
            if "generateContent" in model.supported_generation_methods:
                print(f" - {model.name}")
    except Exception as e:
        print(f"Failed to fetch models: {e}")
