# -*- coding: utf-8 -*-

'''
Copyright 2012-2026 eBay Inc.
Authored by: Jeremy Setton
Licensed under CDDL 1.0
'''

import json

from ebaysdk.connection import OAuthConnection
from ebaysdk.config import Config
from ebaysdk.exception import InvalidRequestError
from ebaysdk.utils import smart_encode

class Connection(OAuthConnection):
    """Browse API class

    API documentation:
    https://developer.ebay.com/api-docs/buy/browse/overview.html

    Supported calls:
    search (item_summary)
    searchByImage (item_summary)
    getItem (item)
    getItemByLegacyId (item)
    getItems (item)
    getItemsByItemGroup (item)
    checkCompatibility (item)

    Doctests:
    >>> b = Connection(config_file=os.environ.get('EBAY_YAML'))
    >>> retval = b.execute('search', {'q': 'Python programming'})
    >>> print(b.response.status_code)
    200
    >>> print(b.error())
    None
    """

    def __init__(self, **kwargs):
        """Browse class constructor.

        Keyword arguments:
        domain        -- API endpoint (default: api.ebay.com)
        config_file   -- YAML defaults (default: ebay.yaml)
        debug         -- debugging enabled (default: False)
        warnings      -- warnings enabled (default: True)
        errors        -- errors enabled (default: True)
        uri           -- API endpoint uri (default: /buy/browse/v1)
        appid         -- eBay application id (client id)
        devid         -- eBay developer id
        certid        -- eBay cert id (client secret)
        siteid        -- eBay country site id (default: EBAY_US)
        version       -- version number (default: v1)
        https         -- execute of https (default: True)
        proxy_host    -- proxy hostname
        proxy_port    -- proxy port number
        timeout       -- HTTP request timeout (default: 20)
        parallel      -- ebaysdk parallel object
        """

        super(Connection, self).__init__(method='GET', **kwargs)

        self.config = Config(domain=kwargs.get('domain', 'api.ebay.com'),
                             connection_kwargs=kwargs,
                             config_file=kwargs.get('config_file', 'ebay.yaml'))

        # override yaml defaults with args sent to the constructor
        self.config.set('domain', kwargs.get('domain', 'api.ebay.com'))
        self.config.set('uri', '/buy/browse/v1')
        self.config.set('https', True, force=True)
        self.config.set('warnings', True)
        self.config.set('errors', True)
        self.config.set('siteid', 'EBAY_US')
        self.config.set('proxy_host', None)
        self.config.set('proxy_port', None)
        self.config.set('appid', None)
        self.config.set('devid', None)
        self.config.set('certid', None)
        self.config.set('version', 'v1')
        self.config.set('service', 'BrowseAPI')
        self.config.set(
            'doc_url', 'https://developer.ebay.com/api-docs/buy/browse/overview.html')

    def build_request_data(self, verb, data, verb_attrs):
        """Build request data for Browse API."""
        if verb in ['searchByImage', 'checkCompatibility'] and isinstance(data, dict):
            return json.dumps(data)
        return ""

    def build_request_query(self, verb, data):
        """Build request query for Browse API."""
        if verb not in ['searchByImage', 'checkCompatibility'] and isinstance(data, dict):
            return {
                key: smart_encode(value)
                for key, value in data.items()
                if (verb not in ["getItem", "checkCompatibility"] or key != "item_id") and value is not None
            }
        return None

    def build_request_method(self, verb):
        """Build request method for Browse API."""
        return 'POST' if verb in ['searchByImage', 'checkCompatibility'] else 'GET'

    def build_request_url(self, verb):
        """Build request URL for Browse API."""
        base_url = super(Connection, self).build_request_url(verb)

        # Map verb to appropriate endpoint
        endpoint_map = {
            'search': '/item_summary/search',
            'searchByImage': '/item_summary/search_by_image',
            'getItem': '/item/{item_id}',
            'getItemByLegacyId': '/item/get_item_by_legacy_id',
            'getItems': '/item/',
            'getItemsByItemGroup': '/item/get_items_by_item_group',
            'checkCompatibility': '/item/{item_id}/check_compatibility',
        }

        endpoint = endpoint_map.get(verb, f'/{verb}')

        # Handle item_id parameter for getItem and checkCompatibility
        if verb in ['getItem', 'checkCompatibility']:
            if not self._request_dict or 'item_id' not in self._request_dict:
                raise InvalidRequestError('item_id is required for getItem and checkCompatibility')
            endpoint = endpoint.format(item_id=self._request_dict['item_id'])

        return base_url + endpoint
