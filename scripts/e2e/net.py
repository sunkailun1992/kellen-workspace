"""冒烟用的 HTTP 客户端：不走代理、不跟随重定向，可以连一个地址而按另一个名字核对服务器证书。"""
from __future__ import annotations

import base64
import http.client
import json
import ssl
from urllib.parse import urlencode, urlsplit

from common import StepFailed


class Reply:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def json(self):
        """响应 JSON 对象；不是对象时给空对象，由调用方按缺了什么报错。"""
        try:
            document = json.loads(self.body)
        except ValueError:
            return {}
        return document if isinstance(document, dict) else {}


def trust(cafile):
    """只信这一个根的 TLS 设置，链与名字照常核对。

    Python 3.13 起缺省再按 RFC 5280 严格检查扩展项；这里的根由这套环境自己签发，只去掉这一项额外检查。"""
    context = ssl.create_default_context(cafile=str(cafile))
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


class _TlsConnection(http.client.HTTPConnection):
    def __init__(self, host, port, tls, server_name, timeout):
        super().__init__(host, port, timeout=timeout)
        self.tls, self.server_name = tls, server_name

    def connect(self):
        super().connect()
        self.sock = self.tls.wrap_socket(self.sock, server_hostname=self.server_name)


def request(method, url, *, tls=None, server_name=None, headers=None, form=None, payload=None, timeout=20):
    """发一个请求，任何 HTTP 状态都原样返回；连不上、证书核不过才算没通过。

    server_name 用在经端口转发或宿主机地址访问的时候：连的是一个地址，证书里写的是服务名。"""
    parts = urlsplit(url)
    if parts.scheme == 'https':
        if tls is None:
            raise ValueError('https 请求要给出信任的根')
        connection = _TlsConnection(parts.hostname, parts.port or 443, tls, server_name or parts.hostname, timeout)
    else:
        connection = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    body, sent = None, dict(headers or {})
    if form is not None:
        body = urlencode(form).encode()
        sent['Content-Type'] = 'application/x-www-form-urlencoded'
    elif payload is not None:
        body = json.dumps(payload).encode()
        sent['Content-Type'] = 'application/json'
    try:
        connection.request(method, (parts.path or '/') + ('?' + parts.query if parts.query else ''), body, sent)
        response = connection.getresponse()
        return Reply(response.status, {name.lower(): value for name, value in response.getheaders()}, response.read())
    except (OSError, http.client.HTTPException) as error:
        raise StepFailed(f'{method} {parts.path} 没有得到响应（{type(error).__name__}）', str(error)) from None
    finally:
        connection.close()


def claims(token):
    """JWT 的声明，只为核对受众与主体，不验签：令牌刚从签发方那里取来，验签是网关的事。"""
    try:
        encoded = token.split('.')[1]
        document = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
    except (IndexError, ValueError):
        raise StepFailed('拿到的令牌不是 JWT') from None
    return document if isinstance(document, dict) else {}
