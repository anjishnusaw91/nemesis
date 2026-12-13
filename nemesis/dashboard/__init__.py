"""Realtime RBAC-protected Dashboard Server for Nemesis."""
from .server import DashboardServer, create_dashboard_server

__all__ = ["DashboardServer", "create_dashboard_server"]
