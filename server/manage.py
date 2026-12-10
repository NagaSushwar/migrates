#!/usr/bin/env python
"""Django entry point for the MigrateOS web app (API + built React files)."""
import os
import sys

if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "migrateos_server.settings")
    from django.core.management import execute_from_command_line
    execute_from_command_line(sys.argv)
