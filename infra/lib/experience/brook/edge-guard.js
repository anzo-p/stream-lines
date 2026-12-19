// CloudFront runs this on each call to Brook. brook.ts fills in the header that passes the token on.
function handler(event) {
  var request = event.request;
  var authorization = request.headers.authorization;
  if (!authorization || !/^Bearer +[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/i.test(authorization.value)) {
    return refuse(401, 'Unauthorized', 'unauthorized', 'Missing or invalid bearer token');
  }
  request.headers['VIEWER_TOKEN_HEADER'] = { value: authorization.value };
  return request;
}

function refuse(statusCode, statusDescription, code, message) {
  return {
    statusCode: statusCode,
    statusDescription: statusDescription,
    headers: { 'content-type': { value: 'application/json' }, 'cache-control': { value: 'no-store' } },
    body: { encoding: 'text', data: JSON.stringify({ code: code, message: message }) }
  };
}
