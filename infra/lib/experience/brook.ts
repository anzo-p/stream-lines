import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as ecr from 'aws-cdk-lib/aws-ecr';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import { tugRuntimeArnParameterName, tugRuntimeName } from '../services/tug-stack';
import { patienceSeconds } from '../conversation';
import { imageTagFromContext } from '../image-tag';
import { BrookSettings } from '../settings';
import { TokenIssuer } from './auth';

const functionTimeout = cdk.Duration.seconds(patienceSeconds('brookLambda'));
const maxConcurrentRequests = 5; // Enforced by rate limit
const originTokenHeader = 'x-origin-verify';

const refuseBeforeLambdaWithoutToken = `
function handler(event) {
  var authorization = event.request.headers.authorization;
  if (authorization && /^Bearer +[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+$/i.test(authorization.value)) {
    return event.request;
  }
  return {
    statusCode: 401,
    statusDescription: 'Unauthorized',
    headers: { 'content-type': { value: 'application/json' }, 'cache-control': { value: 'no-store' } },
    body: { encoding: 'text', data: '{"code":"unauthorized","message":"Missing or invalid bearer token"}' }
  };
}`;

interface BrookProps {
  settings: BrookSettings;
  tokens: TokenIssuer;
}
export function addBrook(stack: cdk.Stack, { settings, tokens }: BrookProps): cloudfront.BehaviorOptions {
  const originToken = new secretsmanager.Secret(stack, 'OriginToken', {
    description: 'CloudFront sends it to Brook, so that Brook refuses calls that bypass CloudFront',
    generateSecretString: { excludePunctuation: true, includeSpace: false, passwordLength: 64 }
  });
  const tugSessionKey = new secretsmanager.Secret(stack, 'TugSessionKey', {
    description: "Keys Brook's Tug session IDs: 32 bytes as hex",
    generateSecretString: {
      excludeCharacters: 'ghijklmnopqrstuvwxyz',
      excludePunctuation: true,
      excludeUppercase: true,
      includeSpace: false,
      passwordLength: 64
    }
  });

  const imageTag = imageTagFromContext(stack, 'brookImageTag');
  const ecrRepository = ecr.Repository.fromRepositoryName(stack, 'EcrRepository', 'stream-lines-brook');

  const logGroup = new logs.LogGroup(stack, 'Logs', {
    removalPolicy: cdk.RemovalPolicy.DESTROY,
    retention: logs.RetentionDays.ONE_WEEK,
  });

  const tugRuntimeArnParameter = stack.formatArn({
    resource: 'parameter',
    resourceName: tugRuntimeArnParameterName.slice(1),
    service: 'ssm',
  });

  const brook = new lambda.DockerImageFunction(stack, 'Function', {
    architecture: lambda.Architecture.ARM_64,
    code: lambda.DockerImageCode.fromEcr(ecrRepository, { tagOrDigest: imageTag }),
    environment: {
      AWS_LWA_INVOKE_MODE: 'response_stream',
      AWS_LWA_PORT: '8080',
      AWS_LWA_READINESS_CHECK_PATH: '/healthz',
      BROOK_JWT_CLIENT_ID: tokens.clientId,
      BROOK_JWT_ISSUER: tokens.issuer,
      BROOK_LISTEN_ADDR: '127.0.0.1:8080',
      BROOK_MODEL_ID: settings.modelId,
      BROOK_ORIGIN_TOKEN_SECRET: originToken.secretArn,
      BROOK_TUG_SESSION_KEY_SECRET: tugSessionKey.secretArn,
      TUG_RUNTIME_ARN_PARAMETER: tugRuntimeArnParameterName
    },
    logGroup,
    memorySize: 256,
    reservedConcurrentExecutions: maxConcurrentRequests,
    timeout: functionTimeout,
  });

  originToken.grantRead(brook);
  tugSessionKey.grantRead(brook);
  brook.addToRolePolicy(
    new iam.PolicyStatement({ actions: ['ssm:GetParameter'], resources: [tugRuntimeArnParameter] })
  );
  const tugRuntimes = stack.formatArn({
    resource: 'runtime',
    resourceName: tugRuntimeName + '-*',
    service: 'bedrock-agentcore',
  });
  brook.addToRolePolicy(
    new iam.PolicyStatement({
      actions: ['bedrock-agentcore:InvokeAgentRuntime'],
      resources: [tugRuntimes, tugRuntimes + '/runtime-endpoint/*']
    })
  );
  for (const statement of modelStatements(stack, settings.modelId)) {
    brook.addToRolePolicy(statement);
  }

  const functionUrl = brook.addFunctionUrl({
    authType: lambda.FunctionUrlAuthType.NONE,
    invokeMode: lambda.InvokeMode.RESPONSE_STREAM
  });

  const toBrook: cloudfront.BehaviorOptions = {
    allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
    cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
    functionAssociations: [
      {
        eventType: cloudfront.FunctionEventType.VIEWER_REQUEST,
        function: new cloudfront.Function(stack, 'RefuseWithoutToken', {
          code: cloudfront.FunctionCode.fromInline(refuseBeforeLambdaWithoutToken),
          comment: 'Answers 401 to calls to Brook without a bearer token',
          runtime: cloudfront.FunctionRuntime.JS_2_0,
        })
      }
    ],
    origin: new origins.FunctionUrlOrigin(functionUrl, {
      customHeaders: { [originTokenHeader]: originToken.secretValue.unsafeUnwrap() },
      keepaliveTimeout: cdk.Duration.seconds(60),
      readTimeout: cdk.Duration.seconds(60),
    }),
    originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
    responseHeadersPolicy: cloudfront.ResponseHeadersPolicy.SECURITY_HEADERS,
    viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
  };

  return toBrook;
}

function modelStatements(stack: cdk.Stack, modelId: string): iam.PolicyStatement[] {
  const actions = ['bedrock:InvokeModelWithResponseStream'];
  const isProfile = /^(global|eu|us|apac)\./.test(modelId);
  const foundationModel = (region: string, id: string) =>
    stack.formatArn({ account: '', region, resource: 'foundation-model', resourceName: id, service: 'bedrock' });
  if (!isProfile) {
    return [new iam.PolicyStatement({ actions, resources: [foundationModel(stack.region, modelId)] })];
  }
  const profileArn = stack.formatArn({ resource: 'inference-profile', resourceName: modelId, service: 'bedrock' });
  const regions = modelId.startsWith('global.') ? [stack.region, ''] : ['*'];
  return [
    new iam.PolicyStatement({
      actions,
      conditions: { StringEquals: { 'aws:RequestedRegion': stack.region } },
      resources: [profileArn],
    }),
    new iam.PolicyStatement({
      actions,
      conditions: { ArnEquals: { 'bedrock:InferenceProfileArn': profileArn } },
      resources: regions.map((region) => foundationModel(region, modelId.slice(modelId.indexOf('.') + 1))),
    })
  ];
}
