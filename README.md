# Universal Finance Manager

Universal Finance Manager is a desktop personal-finance and investment-tracking application built with Python and Tkinter. It launches from a unified hub (`finance_dashboard.py`) across `StockMan`, `BankMan`, `MFMan`, `InsMan`, and `Shared` utilities.

---

## Architecture Overview

```mermaid
graph TD
    Launcher[finance_dashboard.py] --> StockMan[StockMan Module]
    Launcher --> BankMan[BankMan / MFMan / InsMan Modules]

    subgraph StockMan [Stock Portfolio Tracker]
        SM_Main[stocks.py Menu] --> SM_Dash[reporting.py Dashboard]
        SM_Main --> SM_Trade[trade_manager.py & trade_add.py]
        SM_Main --> SM_Watch[watchlist_menu.py]
        SM_Watch --> SM_AI[ai_analyzer.py Gemini Integration]
        SM_Main --> SM_Drive[drive_sync.py Cloud Sync]
    end

    subgraph BankMan [Bank, Mutual Fund & Insurance Trackers]
        BM_Main[banks.py Menu] --> BM_Ledger[Bank, FD, PPF, Loan, CC Ledgers]
        BM_Main --> MF_Mod[MFMan - Mutual Funds]
        BM_Main --> INS_Mod[InsMan - Insurance Policies]
    end

    subgraph SharedUtilities [Shared Utilities]
        Shared_Db[globals.py - Database Connections]
        Shared_Cfg[local_settings.py - External User Settings]
        Shared_UI[gui_utils.py & dialog_utils.py]
    end

    StockMan --> SharedUtilities
    BankMan --> SharedUtilities
```

---

## Key Features

### StockMan (Stock Portfolio Tracker)
- **Interactive Portfolio Analytics:** Displays stock-wise performance, realized/unrealized P&L, holdings, sector allocation, and chronological trade ledgers.
- **FIFO Profit & Loss Engine:** Allocates sells against buys in First-In-First-Out order and calculates annualized returns (XIRR).
- **Corporate Actions Reconciliation:** Fetches dividends, splits, and bonus issues via `yfinance` and flags mismatches against local records.
- **Gemini AI Advisor:** Uses `StockMan/ai_analyzer.py` model cascade for plain-English technical insights, buy/sell scans, IPO reviews, and daily picks.
- **Central Excel Workbook & Google Drive Sync:** Maintains `data/FinanceManager_Data.xlsx` with optional Google Drive backup and advice sync.

### BankMan, MFMan & InsMan (Banking, Mutual Funds & Insurance)
- **Accounts & Ledgers:** Track bank accounts, fixed deposits, PPF, credit cards, loans, budget heads, and categorized cashflows.
- **MFMan & InsMan:** Dedicated workflows for mutual fund holdings/transactions and insurance policies/premiums linked directly to bank entries.
- **Excel Import:** Import statements via file picker using optional external defaults configured in `settings.json`.

---

## Privacy & Security Hygiene

- **Ignored Personal Data:** Runtime SQLite databases (`data/*.db`), Excel workbooks (`*.xlsx`), AI reports, backups, and logs are excluded via `.gitignore`.
- **Externalized Credentials & Local Preferences:** Secrets (`api_key.txt`, `credentials.json`, `token.json`) and machine-specific preferences (`settings.json`) are stored outside the repository under `%APPDATA%\FinanceManager\` (Windows) or `~/.config/FinanceManager/` (Linux/macOS).
- **Templates Provided Safely:** Use `api_key.txt.template` and `credentials.json.template` as references without committing real keys.

---

## Installation & Setup

### 1. Prerequisites
- Python **3.10+** (tested on Python 3.13) with Tkinter enabled.

### 2. Install Dependencies
```bash
python -m pip install -r requirements.txt
```

### 3. Configure Gemini AI API Key (Optional)
Create a key in [Google AI Studio](https://aistudio.google.com/), then configure it outside the project repository:
- **File (Recommended):** Save `api_key.txt` (1 key per line, matching `api_key.txt.template`) inside:
  - Windows: `%APPDATA%\FinanceManager\api_key.txt`
  - Linux/macOS: `~/.config/FinanceManager/api_key.txt`
- **Environment Variable:** Set `GEMINI_API_KEY` (single key) or `GEMINI_API_KEYS` (comma/newline-separated keys):
  - Windows: `setx GEMINI_API_KEY "YOUR_API_KEY_HERE"`
  - Linux/macOS: `export GEMINI_API_KEY="YOUR_API_KEY_HERE"`

### 4. Configure Google Drive Sync (Optional)
Copy `credentials.json.template` to `%APPDATA%\FinanceManager\credentials.json` (or `~/.config/FinanceManager/credentials.json`), fill in your Google Cloud OAuth Desktop client details, and authenticate on first sync (which saves `token.json` in the same external config directory).

### 5. Customize Local Preferences & Dashboard Background (Optional)
Create `%APPDATA%\FinanceManager\settings.json` (or `~/.config/FinanceManager/settings.json`) to store machine-local settings:
- `"bank_import_default_path"`: Default folder or `.xlsx` workbook opened by BankMan Excel import.
- `"dashboard_background_image"`: Path to your preferred dashboard wallpaper image.
- *(Optional)* `budget_heads_seed.json`: Copy `budget_heads_seed.json.template` into that same external directory to customize starter income/expense categories for newly created databases (if absent, generic starter defaults are used).

Alternatively, place a generic `dashboard_bg.jpg` or `dashboard_bg.png` inside `Pics/` (if absent, the dashboard uses the clean default theme background).

---

## How to Run

Launch the unified dashboard:
```bash
python finance_dashboard.py
```

Run the automated test suite:
```bash
pytest
```

Additional Guides:
- User Guide: [docs/user/user_guide.md](docs/user/user_guide.md)
- Developer Guide: [docs/developer/implementation_guide.md](docs/developer/implementation_guide.md)

---

## Disclaimer & License

- **Disclaimer:** Universal Finance Manager is provided for personal financial record-keeping and informational analytics only. It does not constitute financial, investment, or tax advice.
- **License:** Licensed under the [MIT License](LICENSE).
