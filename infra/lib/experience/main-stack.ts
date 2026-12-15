import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as ecr from 'aws-cdk-lib/aws-ecr';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as route53 from 'aws-cdk-lib/aws-route53';
import * as targets from 'aws-cdk-lib/aws-route53-targets';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import { Construct } from 'constructs';
import { tugRuntimeArnParameterName, tugRuntimeName } from '../services/tug-stack';
import { BrookSettings } from '../settings';
import { ContourStack } from './contour-stack';

interface ExperienceStackProps extends cdk.StackProps {
  contour: ContourStack;
  settings: BrookSettings;
}

// The same values as deployed() in brook/scripts/auth.py
export function brookTokenIssuer(domainName: string) {
  return { audience: `https://${domainName}/api`, clientId: 'brook-cli', issuer: `https://${domainName}` };
}

// Brook's own deadline for Tug is 610 seconds. Lambda must outlast it to send Brook's reply.
const functionTimeout = cdk.Duration.seconds(660);
// Caps the bill and the load on Bedrock. Requests beyond it get 429 from Lambda.
const maxConcurrentRequests = 5;
const originTokenHeader = 'x-origin-verify';

/**
 * The public face: Brook on Lambda behind CloudFront, and later the frontend. Stays up apart
 * from Services: while Tug is down, Brook replies that it is offline.
 */
export class ExperienceStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: ExperienceStackProps) {
    super(scope, id, props);

    const { contour, settings } = props;
    const tokenIssuer = brookTokenIssuer(settings.domainName);

    const originToken = new secretsmanager.Secret(this, 'OriginToken', {
      description: 'CloudFront sends it to Brook, so that Brook refuses calls that bypass CloudFront',
      generateSecretString: { excludePunctuation: true, includeSpace: false, passwordLength: 64 }
    });
    const tugSessionKey = new secretsmanager.Secret(this, 'TugSessionKey', {
      description: "Keys Brook's Tug session IDs: 32 bytes as hex",
      generateSecretString: {
        excludeCharacters: 'ghijklmnopqrstuvwxyz',
        excludePunctuation: true,
        excludeUppercase: true,
        includeSpace: false,
        passwordLength: 64
      }
    });

    // Tug deploys use the same pattern: a new tag in context moves the function to the new image.
    const imageTag = this.node.tryGetContext('brookImageTag') ?? 'latest';
    const ecrRepository = ecr.Repository.fromRepositoryName(this, 'EcrRepository', 'stream-lines-brook');

    const logGroup = new logs.LogGroup(this, 'Logs', {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: cdk.RemovalPolicy.DESTROY
    });

    const tugRuntimeArnParameter = this.formatArn({
      service: 'ssm',
      resource: 'parameter',
      resourceName: tugRuntimeArnParameterName.slice(1)
    });

    const brook = new lambda.DockerImageFunction(this, 'Function', {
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
        BROOK_JWT_AUDIENCE: tokenIssuer.audience,
        BROOK_JWT_CLIENT_ID: tokenIssuer.clientId,
        BROOK_JWT_ISSUER: tokenIssuer.issuer,
        BROOK_JWT_PUBLIC_KEY: settings.jwtPublicKey,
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
    const tugRuntimes = this.formatArn({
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
    for (const statement of this.modelStatements(settings.modelId)) {
      brook.addToRolePolicy(statement);
    }

    const functionUrl = brook.addFunctionUrl({
      authType: lambda.FunctionUrlAuthType.NONE,
      invokeMode: lambda.InvokeMode.RESPONSE_STREAM
    });

    const distribution = new cloudfront.Distribution(this, 'Distribution', {
      comment: 'Brook',
      certificate: contour.certificate,
      domainNames: [settings.domainName],
      enableIpv6: true,
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
      minimumProtocolVersion: cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
      webAclId: contour.webAclArn,
      defaultBehavior: {
        origin: new origins.FunctionUrlOrigin(functionUrl, {
          customHeaders: { [originTokenHeader]: originToken.secretValue.unsafeUnwrap() },
          // Streamed replies send a keepalive every 15 seconds. A reply that is not streamed must come within this.
          readTimeout: cdk.Duration.seconds(60),
          keepaliveTimeout: cdk.Duration.seconds(60)
        }),
        allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
        cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
        originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
        responseHeadersPolicy: cloudfront.ResponseHeadersPolicy.SECURITY_HEADERS,
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY
      }
    });

    const zone = route53.HostedZone.fromLookup(this, 'Zone', { domainName: settings.hostedZoneName });
    const alias = route53.RecordTarget.fromAlias(new targets.CloudFrontTarget(distribution));
    new route53.ARecord(this, 'Ipv4', { zone, recordName: settings.domainName, target: alias });
    new route53.AaaaRecord(this, 'Ipv6', { zone, recordName: settings.domainName, target: alias });

    // CloudFront and its web ACL for $0 a month. Above the allowance AWS may slow requests but never charges.
    new cdk.CfnResource(this, 'FreePlan', {
      type: 'AWS::PricingPlanManager::Subscription',
      properties: {
        PlanFamily: 'CloudFront',
        PlanTier: 'FREE',
        ResourceArns: [distribution.distributionArn, contour.webAclArn]
      }
    });

    new cdk.CfnOutput(this, 'Url', { value: `https://${settings.domainName}` });
  }

  /** Brook's /v1/chat streams from one model, through an inference profile or directly. */
  private modelStatements(modelId: string): iam.PolicyStatement[] {
    const actions = ['bedrock:InvokeModelWithResponseStream'];
    const isProfile = /^(global|eu|us|apac)\./.test(modelId);
    const foundationModel = (region: string, id: string) =>
      this.formatArn({ service: 'bedrock', region, account: '', resource: 'foundation-model', resourceName: id });
    if (!isProfile) {
      return [new iam.PolicyStatement({ actions, resources: [foundationModel(this.region, modelId)] })];
    }
    const profileArn = this.formatArn({ service: 'bedrock', resource: 'inference-profile', resourceName: modelId });
    const regions = modelId.startsWith('global.') ? [this.region, ''] : ['*'];
    return [
      new iam.PolicyStatement({
        actions,
        resources: [profileArn],
        conditions: { StringEquals: { 'aws:RequestedRegion': this.region } }
      }),
      new iam.PolicyStatement({
        actions,
        resources: regions.map((region) => foundationModel(region, modelId.slice(modelId.indexOf('.') + 1))),
        conditions: { ArnEquals: { 'bedrock:InferenceProfileArn': profileArn } }
      })
    ];
  }
}
