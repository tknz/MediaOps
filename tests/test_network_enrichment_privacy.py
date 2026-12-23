import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.services import network_enrichment as network


class NetworkPrivacyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(network._isp_cache, clear=True))
        network._resolve.cache_clear()
        self.addCleanup(network._resolve.cache_clear)
        self.dns = self.enterContext(patch.object(network.socket, 'gethostbyaddr'))
        self.http = self.enterContext(patch.object(network.httpx, 'AsyncClient'))

    async def test_opt_out_prevents_external_lookups(self):
        with patch.object(network.settings, 'enable_isp_lookup', False):
            self.assertIsNone(network.reverse_dns('8.8.8.8'))
            self.assertIsNone((await network.lookup_isp('8.8.8.8'))['isp'])
        self.http.assert_not_called()
        self.dns.assert_not_called()

    async def test_non_public_or_invalid_addresses_stay_local_even_with_opt_in(self):
        with patch.object(network.settings, 'enable_isp_lookup', True):
            for address in ('10.0.0.1', '172.31.0.1', '192.168.0.1', '127.0.0.1',
                            '100.64.0.1', '169.254.0.1', '224.0.0.1', '::1', 'fc00::1',
                            'fe80::1%eth0', '::ffff:10.0.0.1', 'ff02::1', 'host.example',
                            '8.8.8.8/extra', '2606:4700:4700::1111%interface'):
                with self.subTest(address=address):
                    self.assertIsNone(network.reverse_dns(address))
                    await network.lookup_isp(address)
        self.http.assert_not_called()
        self.dns.assert_not_called()

    async def test_enabled_lookups_use_canonical_address_and_respect_opt_out_after_cache(self):
        self.dns.return_value = ('resolver.example', [], [])
        client = self.http.return_value.__aenter__.return_value
        response = Mock()
        response.json.return_value = {'connection': {'isp': 'Example'}}
        client.get = AsyncMock(return_value=response)
        with patch.object(network.settings, 'enable_isp_lookup', True):
            for address in ('::ffff:8.8.8.8', '8.8.8.8'):
                self.assertEqual(network.reverse_dns(address), 'resolver.example')
                self.assertEqual((await network.lookup_isp(address))['isp'], 'Example')
        with patch.object(network.settings, 'enable_isp_lookup', False):
            self.assertIsNone(network.reverse_dns('8.8.8.8'))
            self.assertIsNone((await network.lookup_isp('8.8.8.8'))['isp'])
        self.dns.assert_called_once_with('8.8.8.8')
        client.get.assert_awaited_once_with(
            'https://ipwho.is/8.8.8.8', params={'fields': 'success,connection'})
