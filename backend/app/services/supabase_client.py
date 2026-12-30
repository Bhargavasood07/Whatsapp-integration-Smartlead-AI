"""Lazy Supabase REST clients for server-side Python services.

The application currently uses psycopg/DATABASE_URL for relational queries.
These clients are available for Supabase Auth, Storage, and PostgREST operations.
Never return the admin client to a browser or an untrusted user.
"""

from functools import lru_cache

from supabase import Client, create_client

from app.config import settings


@lru_cache(maxsize=1)
def get_supabase_public_client() -> Client:
    """Create a client using the publishable key (RLS remains enforced)."""
    if not settings.supabase_url or not settings.supabase_publishable_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY are required for the public Supabase client."
        )
    return create_client(settings.supabase_url, settings.supabase_publishable_key)


@lru_cache(maxsize=1)
def get_supabase_admin_client() -> Client:
    """Create a server-only client using the secret key or legacy service-role key."""
    admin_key = settings.supabase_admin_key
    if not settings.supabase_url or not admin_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SECRET_KEY are required for the admin Supabase client."
        )
    return create_client(settings.supabase_url, admin_key)
