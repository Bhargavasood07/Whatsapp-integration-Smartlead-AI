import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("Daily Sheet Verification", icon="📅")
api_client.require_login()

ui_theme.render_hero(
    "Daily Google Sheet Refresh & Old-vs-New Verification",
    "Every day automatically archives yesterday's Old Sheet, refreshes today's New Sheet live, verifies SHA-256 deltas, and prepares Excel (.xlsx), CSV, and ZIP downloads for audit verification.",
    '<span class="badge b-pos">Daily Rollover · Old vs New Downloads Ready</span>',
)

ui_theme.render_daily_verification_panel(api_client, key_prefix="verify_page", show_header=False)
