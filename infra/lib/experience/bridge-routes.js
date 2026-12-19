// Bridge draws its own routes, like /conversations/<id>, in the browser from 200.html.
function handler(event) {
  var request = event.request;
  var fileName = request.uri.split('/').pop();
  var isBridgeRoute = request.uri !== '/' && fileName.indexOf('.') === -1;
  if (isBridgeRoute) request.uri = '/200.html';
  return request;
}
