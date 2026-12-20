import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import { BrookSettings } from '../../settings';
import { SignIn } from '../auth';
import { EdgeStack } from '../edge-stack';

const bridgeBuild = join(__dirname, '../../../../bridge/build');
const cloudfrontRoutesFile = join(__dirname, 'cloudfront-routes.js');
const bridgeFallbackPage = '200.html';

function cloudfrontRoutesCode(): string {
  const code = readFileSync(cloudfrontRoutesFile, 'utf8');
  if (!code.includes(`'/${bridgeFallbackPage}'`))
    throw new Error(`${cloudfrontRoutesFile} must serve /${bridgeFallbackPage}, the page Bridge builds for its routes`);
  return code;
}

interface BridgeProps {
  edge: EdgeStack;
  settings: BrookSettings;
  sharedDistributionProps: Partial<cloudfront.DistributionProps>;
  signIn: SignIn;
  toBrook: cloudfront.BehaviorOptions;
}

export function addBridge(
  stack: cdk.Stack,
  { edge, settings, sharedDistributionProps, signIn, toBrook }: BridgeProps
): cloudfront.Distribution {
  const bridgeFiles = new s3.Bucket(stack, 'BridgeFiles', {
    autoDeleteObjects: true,
    blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
    encryption: s3.BucketEncryption.S3_MANAGED,
    enforceSSL: true,
    removalPolicy: cdk.RemovalPolicy.DESTROY
  });
  const distribution = new cloudfront.Distribution(stack, 'BridgeDistribution', {
    ...sharedDistributionProps,
    additionalBehaviors: {
      '/v1/*': toBrook,
      '/oauth2/*': {
        allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
        cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
        origin: new origins.HttpOrigin(signIn.domainName),
        originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY
      }
    },
    comment: 'Bridge, with Brook under /v1 and sign-in under /oauth2',
    certificate: edge.bridgeCertificate,
    defaultRootObject: 'index.html',
    defaultBehavior: {
      origin: origins.S3BucketOrigin.withOriginAccessControl(bridgeFiles, {
        originAccessLevels: [
          cloudfront.AccessLevel.READ,
          cloudfront.AccessLevel.LIST // lets S3 answer 404 when file missing, instead of 403
        ]
      }),
      allowedMethods: cloudfront.AllowedMethods.ALLOW_GET_HEAD,
      cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
      functionAssociations: [
        {
          eventType: cloudfront.FunctionEventType.VIEWER_REQUEST,
          function: new cloudfront.Function(stack, 'BridgeRoutes', {
            code: cloudfront.FunctionCode.fromInline(cloudfrontRoutesCode()),
            comment: "Serves Bridge's page for its own routes, like /conversations/<id>",
            runtime: cloudfront.FunctionRuntime.JS_2_0
          })
        }
      ],
      responseHeadersPolicy: bridgeHeaders(stack),
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS
    },
    domainNames: [settings.bridgeDomainName]
  });
  cdk.Annotations.of(distribution).acknowledgeWarning(
    '@aws-cdk/aws-cloudfront-origins:listBucketSecurityRisk',
    'The distribution serves index.html as its root, so S3 never lists the bucket'
  );
  uploadBridge(stack, bridgeFiles, distribution, signIn);
  return distribution;
}

function bridgeHeaders(stack: cdk.Stack): cloudfront.ResponseHeadersPolicy {
  return new cloudfront.ResponseHeadersPolicy(stack, 'BridgeHeaders', {
    comment: "Bridge's page: no framing, no other windows, HTTPS only, no sniffing, no referrer",
    customHeadersBehavior: {
      customHeaders: [
        { header: 'Cross-Origin-Opener-Policy', value: 'same-origin', override: true },
        { header: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=()', override: true }
      ]
    },
    securityHeadersBehavior: {
      contentSecurityPolicy: { contentSecurityPolicy: "frame-ancestors 'none'", override: true },
      contentTypeOptions: { override: true },
      frameOptions: { frameOption: cloudfront.HeadersFrameOption.DENY, override: true },
      referrerPolicy: { referrerPolicy: cloudfront.HeadersReferrerPolicy.NO_REFERRER, override: true },
      strictTransportSecurity: { accessControlMaxAge: cdk.Duration.days(365), override: true }
    }
  });
}

function uploadBridge(stack: cdk.Stack, bucket: s3.IBucket, distribution: cloudfront.IDistribution, signIn: SignIn) {
  if (!existsSync(join(bridgeBuild, 'index.html'))) {
    cdk.Annotations.of(stack).addWarning(
      'Bridge is not built, so its page stays as it was. Run npm run build in bridge.'
    );
    return;
  }
  if (!existsSync(join(bridgeBuild, bridgeFallbackPage))) {
    throw new Error(`Bridge's build has no ${bridgeFallbackPage} for its routes. Run npm run build in bridge.`);
  }
  const hashedFiles = '_app/immutable/*';
  const hashed = new s3deploy.BucketDeployment(stack, 'BridgeHashedFiles', {
    cacheControl: [s3deploy.CacheControl.fromString('public, max-age=31536000, immutable')],
    destinationBucket: bucket,
    exclude: ['*'],
    include: [hashedFiles],
    prune: false,
    sources: [s3deploy.Source.asset(bridgeBuild)]
  });
  const page = new s3deploy.BucketDeployment(stack, 'BridgePage', {
    cacheControl: [s3deploy.CacheControl.fromString('no-cache')],
    destinationBucket: bucket,
    distribution,
    distributionPaths: ['/*'],
    exclude: [hashedFiles],
    sources: [
      s3deploy.Source.asset(bridgeBuild),
      s3deploy.Source.jsonData('config.json', {
        clientId: signIn.clientId,
        scopes: signIn.scopes,
        signInUrl: signIn.url
      })
    ]
  });
  // page names the hashed files, so they go first.
  page.node.addDependency(hashed);
}
