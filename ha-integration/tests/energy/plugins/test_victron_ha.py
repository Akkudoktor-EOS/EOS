"""Victron HACS entity contracts: signed telemetry, bounded ESS writes and release."""
from unittest import TestCase

from helpers.victron import VictronContract


class VictronTests(VictronContract, TestCase):
    plugin_id = 'victron_ha'
