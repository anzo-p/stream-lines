import * as cdk from 'aws-cdk-lib';
import * as agentcore from 'aws-cdk-lib/aws-bedrockagentcore';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as ecr from 'aws-cdk-lib/aws-ecr';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { languageModelId, patienceSeconds } from '../../conversation';
import { imageTagFromContext } from '../../image-tag';
import { TokenIssuer } from '../auth';
import { tugRuntimeArnParameterName, tugRuntimeName } from '../tug';

const functionTimeout = cdk.Duration.seconds(patienceSeconds('brookLambda'));
const maxConcurrentRequestsForAllUsers = 20;
const viewerTokenHeader = 'x-viewer-authorization';

const cloudfrontGuardFile = join(__dirname, 'cloudfront-guard.js');
const viewerTokenHeaderPlaceholder = 'VIEWER_TOKEN_HEADER';

function cloudfrontGuardCode(): string {
  const code = readFileSync(cloudfrontGuardFile, 'utf8');
  if (!code.includes(viewerTokenHeaderPlaceholder))
    throw new Error(`${cloudfrontGuardFile} must pass the token on in the ${viewerTokenHeaderPlaceholder} header`);
  return code.split(viewerTokenHeaderPlaceholder).join(viewerTokenHeader);
}

interface BrookProps {
  preferences: agentcore.CfnMemory;
  tokens: TokenIssuer;
  users: cognito.IUserPool;
}
export function addBrook(stack: cdk.Stack, { preferences, tokens, users }: BrookProps): cloudfront.BehaviorOptions {
  const tugSessionKey = new secretsmanager.Secret(stack, 'TugSessionKey', {
    description: "Keys Brook's Tug session and actor IDs: 32 bytes as hex. A new key loses the users' preferences",
    generateSecretString: {
      excludeCharacters: 'ghijklmnopqrstuvwxyz',
      excludePunctuation: true,
      excludeUppercase: true,
      includeSpace: false,
      passwordLength: 64
    }
  });

  const conversations = new dynamodb.Table(stack, 'Conversations', {
    billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
    deletionProtection: true,
    partitionKey: { name: 'userId', type: dynamodb.AttributeType.STRING },
    removalPolicy: cdk.RemovalPolicy.RETAIN,
    sortKey: { name: 'conversationId', type: dynamodb.AttributeType.STRING },
    tableName: 'StreamLines-Conversations',
    timeToLiveAttribute: 'expiresAt'
  });

  const sharedAnswers = new dynamodb.Table(stack, 'SharedAnswers', {
    billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
    deletionProtection: true,
    partitionKey: { name: 'sharedAnswerId', type: dynamodb.AttributeType.STRING },
    removalPolicy: cdk.RemovalPolicy.RETAIN,
    tableName: 'StreamLines-SharedAnswers',
    timeToLiveAttribute: 'expiresAt'
  });

  const imageTag = imageTagFromContext(stack, 'brookImageTag');
  const ecrRepository = ecr.Repository.fromRepositoryName(stack, 'EcrRepository', 'stream-lines-brook');

  const logGroup = new logs.LogGroup(stack, 'Logs', {
    removalPolicy: cdk.RemovalPolicy.DESTROY,
    retention: logs.RetentionDays.ONE_WEEK
  });

  const tugRuntimeArnParameter = stack.formatArn({
    resource: 'parameter',
    resourceName: tugRuntimeArnParameterName.slice(1),
    service: 'ssm'
  });

  const brook = new lambda.DockerImageFunction(stack, 'Function', {
    architecture: lambda.Architecture.ARM_64,
    code: lambda.DockerImageCode.fromEcr(ecrRepository, { tagOrDigest: imageTag }),
    environment: {
      AWS_LWA_INVOKE_MODE: 'response_stream',
      AWS_LWA_PORT: '8080',
      AWS_LWA_READINESS_CHECK_PATH: '/healthz',
      BROOK_CONVERSATIONS_TABLE: conversations.tableName,
      BROOK_JWT_CLIENT_ID: tokens.clientId,
      BROOK_JWT_ISSUER: tokens.issuer,
      BROOK_JWT_REQUEST_HEADER: viewerTokenHeader,
      BROOK_JWT_SCOPE: tokens.scope,
      BROOK_LISTEN_ADDR: '127.0.0.1:8080',
      BROOK_PREFERENCES_MEMORY_ID: preferences.attrMemoryId,
      BROOK_SHARED_ANSWERS_TABLE: sharedAnswers.tableName,
      BROOK_TUG_SESSION_KEY_SECRET: tugSessionKey.secretArn,
      BROOK_USER_POOL_ID: users.userPoolId,
      TUG_RUNTIME_ARN_PARAMETER: tugRuntimeArnParameterName
    },
    logGroup,
    memorySize: 256,
    reservedConcurrentExecutions: maxConcurrentRequestsForAllUsers,
    timeout: functionTimeout
  });

  tugSessionKey.grantRead(brook);
  conversations.grant(brook, 'dynamodb:DeleteItem', 'dynamodb:GetItem', 'dynamodb:PutItem', 'dynamodb:Query');
  sharedAnswers.grant(brook, 'dynamodb:DeleteItem', 'dynamodb:GetItem', 'dynamodb:PutItem');
  users.grant(brook, 'cognito-idp:AdminGetUser');
  brook.addToRolePolicy(
    new iam.PolicyStatement({ actions: ['ssm:GetParameter'], resources: [tugRuntimeArnParameter] })
  );
  const tugRuntimes = stack.formatArn({
    resource: 'runtime',
    resourceName: tugRuntimeName + '-*',
    service: 'bedrock-agentcore'
  });
  brook.addToRolePolicy(
    new iam.PolicyStatement({
      actions: ['bedrock-agentcore:InvokeAgentRuntime'],
      resources: [tugRuntimes, tugRuntimes + '/runtime-endpoint/*']
    })
  );
  brook.addToRolePolicy(
    new iam.PolicyStatement({
      actions: ['bedrock-agentcore:BatchDeleteMemoryRecords', 'bedrock-agentcore:ListMemoryRecords'],
      resources: [preferences.attrMemoryArn]
    })
  );
  for (const statement of modelStatements(stack, languageModelId())) {
    brook.addToRolePolicy(statement);
  }

  const functionUrl = brook.addFunctionUrl({
    authType: lambda.FunctionUrlAuthType.AWS_IAM,
    invokeMode: lambda.InvokeMode.RESPONSE_STREAM
  });

  const toBrook: cloudfront.BehaviorOptions = {
    allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
    cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
    functionAssociations: [
      {
        eventType: cloudfront.FunctionEventType.VIEWER_REQUEST,
        function: new cloudfront.Function(stack, 'RefuseWithoutToken', {
          code: cloudfront.FunctionCode.fromInline(cloudfrontGuardCode()),
          comment: 'Refuses calls to Brook without a bearer token or a body hash, and passes the token on',
          runtime: cloudfront.FunctionRuntime.JS_2_0
        })
      }
    ],
    origin: origins.FunctionUrlOrigin.withOriginAccessControl(functionUrl, {
      keepaliveTimeout: cdk.Duration.seconds(60),
      readTimeout: cdk.Duration.seconds(60)
    }),
    originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
    responseHeadersPolicy: brookHeaders(stack),
    viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY
  };

  return toBrook;
}

function brookHeaders(stack: cdk.Stack): cloudfront.ResponseHeadersPolicy {
  return new cloudfront.ResponseHeadersPolicy(stack, 'BrookHeaders', {
    comment: "AWS's SecurityHeadersPolicy, plus the WWW-Authenticate that function URLs rename",
    customHeadersBehavior: {
      customHeaders: [{ header: 'WWW-Authenticate', override: false, value: 'Bearer' }]
    },
    removeHeaders: ['x-amzn-remapped-www-authenticate'],
    securityHeadersBehavior: {
      contentTypeOptions: { override: true },
      frameOptions: { frameOption: cloudfront.HeadersFrameOption.SAMEORIGIN, override: false },
      referrerPolicy: {
        override: false,
        referrerPolicy: cloudfront.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN
      },
      strictTransportSecurity: { accessControlMaxAge: cdk.Duration.days(365), override: false },
      xssProtection: { modeBlock: true, override: false, protection: true }
    }
  });
}

function modelStatements(stack: cdk.Stack, modelId: string): iam.PolicyStatement[] {
  const actions = ['bedrock:InvokeModel', 'bedrock:InvokeModelWithResponseStream'];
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
      resources: [profileArn]
    }),
    new iam.PolicyStatement({
      actions,
      conditions: { ArnEquals: { 'bedrock:InferenceProfileArn': profileArn } },
      resources: regions.map((region) => foundationModel(region, modelId.slice(modelId.indexOf('.') + 1)))
    })
  ];
}
