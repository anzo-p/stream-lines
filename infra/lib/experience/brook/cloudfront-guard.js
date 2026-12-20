// CloudFront runs this on each call to Brook, then signs the call. brook.ts fills in the header that passes the token on.
function handler(event) {
  var request = event.request;
  var authorization = request.headers.authorization;
  if (!authorization || !/^Bearer +[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/i.test(authorization.value)) {
    return refuse(401, 'Unauthorized', 'unauthorized', 'Missing or invalid bearer token');
  }
  var bodyHash = request.headers['x-amz-content-sha256'];
  var sendsBody = request.method === 'POST' || request.method === 'PUT';
  if (sendsBody && !(bodyHash && /^[0-9a-f]{64}$/.test(bodyHash.value))) {
    return refuse(
      400,
      'Bad Request',
      'missing_body_hash',
      'Send the SHA-256 of the body as hex in x-amz-content-sha256'
    );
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
