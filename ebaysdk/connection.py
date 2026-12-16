# -*- coding: utf-8 -*-

'''
Copyright 2012-2019 eBay Inc.
Authored by: Tim Keefer
Licensed under CDDL 1.0
'''

import hashlib
import json
import re
import os
import tempfile
import time
import uuid
import webbrowser
from pathlib import Path

from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.requests_client import OAuth2Session
from requests import Request, Session
from requests.adapters import HTTPAdapter
from requests.exceptions import RequestException
from urllib3.util.retry import Retry

from xml.dom.minidom import parseString
from xml.parsers.expat import ExpatError

from ebaysdk import log, set_stream_logger, UserAgent
from ebaysdk.utils import getNodeText as getNodeTextUtils, smart_encode, smart_decode
from ebaysdk.utils import getValue, smart_encode_request_data
from ebaysdk.response import Response
from ebaysdk.exception import ConnectionConfigError, ConnectionError, ConnectionResponseError

_DEFAULT_TOKEN_CACHE_DIR = Path(tempfile.gettempdir()) / "ebaysdk_token_cache"


class BaseConnection(object):
    """Base Connection Class."""

    def __init__(self, debug=False, method='GET',
                 proxy_host=None, timeout=20, proxy_port=80,
                 parallel=None, escape_xml=False, **kwargs):

        if debug:
            set_stream_logger()

        self.response = None
        self.request = None
        self.verb = None
        self.config = None
        self.debug = debug
        self.method = method
        self.timeout = timeout
        self.proxy_host = proxy_host
        self.proxy_port = proxy_port
        self.escape_xml = escape_xml
        self.datetime_nodes = []
        self._list_nodes = []

        self.proxies = dict()
        if self.proxy_host:
            proxy = 'http://%s:%s' % (self.proxy_host, self.proxy_port)
            self.proxies = {
                'http': proxy,
                'https': proxy
            }

        self.adapter = HTTPAdapter(
            max_retries=Retry(
                total=3,
                backoff_factor=1.0,
                status_forcelist=(429, 500, 502, 503, 504),
                allowed_methods=('GET', 'POST', 'PUT', 'DELETE'),
                raise_on_status=False,
            )
        )

        self.session = Session()
        self.session.mount('http://', self.adapter)
        self.session.mount('https://', self.adapter)

        self.parallel = parallel

        self.base_list_nodes = []
        self.datetime_nodes = []

        self._reset()

    def debug_callback(self, debug_type, debug_message):
        log.debug('type: ' + str(debug_type) + ' message' + str(debug_message))

    def v(self, *args, **kwargs):
        return getValue(self.response.dict(), *args, **kwargs)

    def getNodeText(self, nodelist):
        return getNodeTextUtils(nodelist)

    def _reset(self):
        self.response = None
        self.request = None
        self.verb = None
        self._list_nodes = []
        self._request_id = None
        self._request_dict = {}
        self._time = time.time()
        self._response_content = None
        self._response_dom = None
        self._response_obj = None
        self._response_soup = None
        self._response_dict = None
        self._response_error = None
        self._resp_body_errors = []
        self._resp_body_warnings = []
        self._resp_codes = []

    def _add_prefix(self, nodes, verb):
        if verb:
            for i, v in enumerate(nodes):
                if not nodes[i].startswith(verb.lower()):
                    nodes[i] = "%sresponse.%s" % (
                        verb.lower(), nodes[i].lower())

    def execute(self, verb, data=None, list_nodes=[], verb_attrs=None, files=None):
        "Executes the HTTP request."
        log.debug('execute: verb=%s data=%s' % (verb, data))

        self._reset()

        self._list_nodes += list_nodes
        self._add_prefix(self._list_nodes, verb)

        if hasattr(self, 'base_list_nodes'):
            self._list_nodes += self.base_list_nodes

        self.build_request(verb, data, verb_attrs, files)
        self.execute_request()

        if hasattr(self.response, 'content'):
            self.process_response()
            self.error_check()

        log.debug('total time=%s' % (time.time() - self._time))

        return self.response

    def build_request(self, verb, data, verb_attrs, files=None):

        self.verb = verb
        self._request_dict = data
        self._request_id = uuid.uuid4()

        method = self.build_request_method(verb)
        url = self.build_request_url(verb)

        headers = self.build_request_headers(verb)
        headers.update({
            'User-Agent': UserAgent,
            'X-EBAY-SDK-REQUEST-ID': str(self._request_id)},
        )

        # if we are adding files, we ensure there is no Content-Type header already defined
        # otherwise Request will use the existing one which is likely not to be multipart/form-data
        # data must also be a dict so we make it so if needed

        request_data = self.build_request_data(verb, data, verb_attrs)
        if files:
            if 'Content-Type' in headers:
                del(headers['Content-Type'])
            if isinstance(request_data, str):  # pylint: disable-msg=E0602
                request_data = {'XMLPayload': request_data}

        params = self.build_request_query(verb, data)

        request = Request(
            method,
            url,
            data=smart_encode_request_data(request_data),
            params=params,
            headers=headers,
            files=files,
        )

        self.request = request.prepare()

    def build_request_headers(self, verb):
        return {}

    def build_request_data(self, verb, data, verb_attrs):
        return ""

    def build_request_query(self, verb, data):
        return None

    def build_request_method(self, verb):
        return self.method

    def build_request_url(self, verb):
        url = "%s://%s%s" % (
            'https' if self.config.get('https', True) else 'http',
            self.config.get('domain'),
            self.config.get('uri')
        )
        return url

    def execute_request(self):

        log.debug("REQUEST (%s): %s %s"
                  % (self._request_id, self.request.method, self.request.url))
        log.debug('headers=%s' % self.request.headers)
        log.debug('body=%s' % self.request.body)

        if self.parallel:
            self.parallel._add_request(self)
            return None

        try:
            self.response = self.session.send(
                self.request,
                verify=True,
                proxies=self.proxies,
                timeout=self.timeout,
                allow_redirects=True
            )
        except RequestException as e:
            raise ConnectionError(str(e)) from e
        finally:
            self.session.close()

        log.debug('RESPONSE (%s):' % self._request_id)
        log.debug('elapsed time=%s' % self.response.elapsed)
        log.debug('status code=%s' % self.response.status_code)
        log.debug('headers=%s' % self.response.headers)
        log.debug('content=%s' % self.response.text)

    def process_response(self, parse_response=True):
        """Post processing of the response"""

        self.response = Response(
            self.response,
            verb=self.verb,
            list_nodes=self._list_nodes,
            datetime_nodes=self.datetime_nodes,
            parse_response=parse_response
        )

        # set for backward compatibility
        self._response_content = self.response.content

        if self.response.status_code != 200:
            self._response_error = self.response.reason

    def error_check(self):
        estr = self.error()

        if estr and self.config.get('errors', True):
            log.error(estr)
            raise ConnectionError(estr, self.response)

    def response_codes(self):
        return self._resp_codes

    def response_status(self):
        "Retuns the HTTP response status string."

        return self.response.reason

    def response_code(self):
        "Returns the HTTP response status code."

        return self.response.status_code

    def response_content(self):
        return self.response.content

    def response_soup(self):
        "Returns a BeautifulSoup object of the response."

        if not self._response_soup:
            try:
                from bs4 import BeautifulStoneSoup
            except ImportError:
                from BeautifulSoup import BeautifulStoneSoup
                log.warning(
                    'DeprecationWarning: BeautifulSoup 3 or earlier is deprecated; install bs4 instead\n')

            self._response_soup = BeautifulStoneSoup(
                smart_decode(self.response_content)
            )

        return self._response_soup

    def response_obj(self):
        log.warning('response_obj() DEPRECATED, use response.reply instead')
        return self.response.reply

    def response_dom(self):
        """ Deprecated: use self.response.dom() instead
        Returns the response DOM (xml.dom.minidom).
        """
        log.warning('response_dom() DEPRECATED, use response.dom instead')

        if not self._response_dom:
            dom = None
            content = None

            try:
                if self.response.content:
                    regex = re.compile(b'xmlns="[^"]+"')
                    content = regex.sub(b'', self.response.content)
                else:
                    content = "<%sResponse></%sResponse>" % (
                        self.verb, self.verb)

                dom = parseString(content)
                self._response_dom = dom.getElementsByTagName(
                    self.verb + 'Response')[0]

            except ExpatError as e:
                raise ConnectionResponseError(
                    "Invalid Verb: %s (%s)" % (self.verb, e), self.response)
            except IndexError:
                self._response_dom = dom

        return self._response_dom

    def response_dict(self):
        "Returns the response dictionary."
        log.warning(
            'response_dict() DEPRECATED, use response.dict() or response.reply instead')

        return self.response.reply

    def response_json(self):
        "Returns the response JSON."
        log.warning('response_json() DEPRECATED, use response.json() instead')

        return self.response.json()

    def _get_resp_body_errors(self):
        """Parses the response content to pull errors.

        Child classes should override this method based on what the errors in the
        XML response body look like. They can choose to look at the 'ack',
        'Errors', 'errorMessage' or whatever other fields the service returns.
        the implementation below is the original code that was part of error()
        """

        if self._resp_body_errors and len(self._resp_body_errors) > 0:
            return self._resp_body_errors

        errors = []

        if self.verb is None:
            return errors

        dom = self.response.dom()
        if dom is None:
            return errors

        return []

    def error(self):
        "Builds and returns the api error message."

        error_array = []
        if self._response_error:
            error_array.append(self._response_error)

        error_array.extend(self._get_resp_body_errors())

        if len(error_array) > 0:
            # Force all errors to be unicode in a proper way
            error_array = [smart_decode(smart_encode(e)) for e in error_array]
            error_string = u"{verb}: {message}".format(
                verb=self.verb, message=u", ".join(error_array))

            return error_string

        return None

    def opendoc(self):
        webbrowser.open(self.config.get('doc_url'))


class OAuthConnection(BaseConnection):
    """Base Connection Class for eBay OAuth 2.0 REST APIs."""

    def __init__(self, **kwargs):
        super(OAuthConnection, self).__init__(**kwargs)

        # REST APIs use JSON rather than XML nodes
        self.datetime_nodes = []
        self.base_list_nodes = []

    def build_request_headers(self, verb):
        """Build standard request headers for eBay REST APIs."""
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {self.access_token}",
            "X-EBAY-C-MARKETPLACE-ID": self.config.get("siteid"),
        }

    def process_response(self, parse_response=True):
        """Post processing for REST JSON responses (supports 2xx status codes)."""
        self._response_content = self.response.content

        if not (200 <= self.response.status_code < 300):
            self._response_error = self.response.reason

    def _get_resp_body_errors(self):
        """Parses JSON response content for eBay REST API errors and warnings."""
        if self._resp_body_errors and len(self._resp_body_errors) > 0:
            return self._resp_body_errors

        errors = []
        warnings = []
        resp_codes = []

        if self.verb is None or not self.response.content:
            return errors

        try:
            response_data = self.response.json()
        except ValueError:
            return errors

        if not isinstance(response_data, dict):
            return errors

        for error in response_data.get("errors", []):
            error_code = error.get("errorId")
            error_category = error.get("category")
            error_message = error.get("message")

            if error_code not in resp_codes:
                resp_codes.append(error_code)

            errors.append(f"Category: {error_category}, Code: {error_code}, {error_message}")

        for warning in response_data.get("warnings", []):
            warning_code = warning.get("errorId")
            warning_category = warning.get("category")
            warning_message = warning.get("message")

            if warning_code not in resp_codes:
                resp_codes.append(warning_code)

            warnings.append(f"Category: {warning_category}, Code: {warning_code}, {warning_message}")

        self._resp_body_warnings = warnings
        self._resp_body_errors = errors
        self._resp_codes = resp_codes

        if self.config.get("warnings") and warnings:
            log.warning("%s: %s\n\n" % (self.verb, "\n".join(warnings)))

        if self.config.get("errors") and errors:
            log.error("%s: %s\n\n" % (self.verb, "\n".join(errors)))

        return errors

    def _token_cache_path(self, client_id):
        """Get token cache path"""
        cache_dir = Path(self.config.get("token_cache_dir", _DEFAULT_TOKEN_CACHE_DIR))
        cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = hashlib.sha256(f"{self.config.get('domain')}:{client_id}".encode()).hexdigest()[:16]
        return cache_dir / f"token_{key}.json"

    def _load_cached_token(self, client_id):
        """Loads cached token"""
        path = self._token_cache_path(client_id)
        try:
            with open(path) as f:
                return json.load(f)
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return None

    def _store_cached_token(self, client_id, token):
        """Stores cached token"""
        path = self._token_cache_path(client_id)
        fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp_token_")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(dict(token), f)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, path)
        except Exception:
            os.unlink(tmp_path)
            raise

    @staticmethod
    def _is_token_expired(token, leeway=60):
        """Checks if token is missing or expired."""
        return not isinstance(token, dict) or token.get("expires_at", 0) - leeway <= time.time()

    @property
    def access_token(self):
        """Get OAuth access token using client credentials flow."""
        client_id = self.config.get("appid")
        client_secret = self.config.get("certid")
        domain = self.config.get("domain")

        if not client_id or not client_secret:
            raise ConnectionConfigError("appid (client id) and certid (client secret) are required for OAuth")

        if not hasattr(self, "_token"):
            self._token = self._load_cached_token(client_id)

        if self._is_token_expired(self._token):
            try:
                with OAuth2Session(
                    client_id=client_id,
                    client_secret=client_secret,
                    scope=f"https://{domain}/oauth/api_scope",
                    token_endpoint_auth_method="client_secret_basic",
                ) as client:
                    client.mount("https://", self.adapter)

                    self._token = client.fetch_token(
                        url=f"https://{domain}/identity/v1/oauth2/token",
                        grant_type="client_credentials",
                        proxies=self.proxies,
                        timeout=self.timeout,
                    )
            except (OAuthError, RequestException) as e:
                raise ConnectionError(f"Failed to get access token: {e}") from e

            self._store_cached_token(client_id, self._token)

        return self._token["access_token"]
