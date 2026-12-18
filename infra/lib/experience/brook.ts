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
import { EdgeStack } from './edge-stack';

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
  edge: EdgeStack;
  settings: BrookSettings;
  sharedDistributionProps: Partial<cloudfront.DistributionProps>;
  tokens: TokenIssuer;
}
export function addBrook(
  stack: cdk.Stack,
  { edge, settings, sharedDistributionProps, tokens }: BrookProps
): { distribution: cloudfront.Distribution; toBrook: cloudfront.BehaviorOptions } {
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
    retention: logs.RetentionDays.ONE_WEEK,
    removalPolicy: cdk.RemovalPolicy.DESTROY
  });

  const tugRuntimeArnParameter = stack.formatArn({
    service: 'ssm',
    resource: 'parameter',
    resourceName: tugRuntimeArnParameterName.slice(1)
  });

  const brook = new lambda.DockerImageFunction(stack, 'Function', {
    code: lambda.DockerImageCode.fromEcr(ecrRepository, { tagOrDigest: imageTag }),
    architecture: lambda.Architecture.ARM_64,
    memorySize: 256,
    timeout: functionTimeout,
    reservedConcurrentExecutions: maxConcurrentRequests,
    logGroup,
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
    }
  });

  originToken.grantRead(brook);
  tugSessionKey.grantRead(brook);
  brook.addToRolePolicy(
    new iam.PolicyStatement({ actions: ['ssm:GetParameter'], resources: [tugRuntimeArnParameter] })
  );
  const tugRuntimes = stack.formatArn({
    service: 'bedrock-agentcore',
    resource: 'runtime',
    resourceName: tugRuntimeName + '-*'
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
    origin: new origins.FunctionUrlOrigin(functionUrl, {
      customHeaders: { [originTokenHeader]: originToken.secretValue.unsafeUnwrap() },
      readTimeout: cdk.Duration.seconds(60),
      keepaliveTimeout: cdk.Duration.seconds(60)
    }),
    allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
    cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
    originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
    responseHeadersPolicy: cloudfront.ResponseHeadersPolicy.SECURITY_HEADERS,
    viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
    functionAssociations: [
      {
        eventType: cloudfront.FunctionEventType.VIEWER_REQUEST,
        function: new cloudfront.Function(stack, 'RefuseWithoutToken', {
          comment: 'Answers 401 to calls to Brook without a bearer token',
          runtime: cloudfront.FunctionRuntime.JS_2_0,
          code: cloudfront.FunctionCode.fromInline(refuseBeforeLambdaWithoutToken)
        })
      }
    ]
  };

  const distribution = new cloudfront.Distribution(stack, 'Distribution', {
    ...sharedDistributionProps,
    comment: 'Brook',
    certificate: edge.certificate,
    domainNames: [settings.domainName],
    defaultBehavior: toBrook
  });

  return { distribution, toBrook };
}

function modelStatements(stack: cdk.Stack, modelId: string): iam.PolicyStatement[] {
  const actions = ['bedrock:InvokeModelWithResponseStream'];
  const isProfile = /^(global|eu|us|apac)\./.test(modelId);
  const foundationModel = (region: string, id: string) =>
    stack.formatArn({ service: 'bedrock', region, account: '', resource: 'foundation-model', resourceName: id });
  if (!isProfile) {
    return [new iam.PolicyStatement({ actions, resources: [foundationModel(stack.region, modelId)] })];
  }
  const profileArn = stack.formatArn({ service: 'bedrock', resource: 'inference-profile', resourceName: modelId });
  const regions = modelId.startsWith('global.') ? [stack.region, ''] : ['*'];
  return [
    new iam.PolicyStatement({
      actions,
      resources: [profileArn],
      conditions: { StringEquals: { 'aws:RequestedRegion': stack.region } }
    }),
    new iam.PolicyStatement({
      actions,
      resources: regions.map((region) => foundationModel(region, modelId.slice(modelId.indexOf('.') + 1))),
      conditions: { ArnEquals: { 'bedrock:InferenceProfileArn': profileArn } }
    })
  ];
}
