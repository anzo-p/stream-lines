import { existsSync } from 'node:fs';
import { join } from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import { BrookSettings } from '../settings';
import { SignIn } from './auth';
import { EdgeStack } from './edge-stack';

const bridgeBuild = join(__dirname, '../../../bridge/build');

interface BridgeProps {
  edge: EdgeStack;
  settings: BrookSettings;
  sharedDistributionProps: Partial<cloudfront.DistributionProps>;
  toBrook: cloudfront.BehaviorOptions;
  signIn: SignIn;
}

export function addBridge(
  stack: cdk.Stack,
  { edge, settings, sharedDistributionProps, toBrook, signIn }: BridgeProps
): cloudfront.Distribution {
  const bridgeFiles = new s3.Bucket(stack, 'BridgeFiles', {
    blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
    encryption: s3.BucketEncryption.S3_MANAGED,
    enforceSSL: true,
    removalPolicy: cdk.RemovalPolicy.DESTROY,
    autoDeleteObjects: true
  });
  const distribution = new cloudfront.Distribution(stack, 'BridgeDistribution', {
    ...sharedDistributionProps,
    comment: 'Bridge, with Brook under /v1 and sign-in under /oauth2',
    certificate: edge.bridgeCertificate,
    domainNames: [settings.bridgeDomainName],
    defaultRootObject: 'index.html',
    defaultBehavior: {
      origin: origins.S3BucketOrigin.withOriginAccessControl(bridgeFiles, {
        originAccessLevels: [
          cloudfront.AccessLevel.READ,
          cloudfront.AccessLevel.LIST   // lets S3 answer 404 when file missing, instead of 403
        ]
      }),
      allowedMethods: cloudfront.AllowedMethods.ALLOW_GET_HEAD,
      cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
      responseHeadersPolicy: bridgeHeaders(stack),
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS
    },
    additionalBehaviors: {
      '/v1/*': toBrook,
      '/oauth2/*': {
        origin: new origins.HttpOrigin(signIn.domainName),
        allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
        cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
        originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY
      }
    }
  });
  uploadBridge(stack, bridgeFiles, distribution, signIn);
  return distribution;
}

function bridgeHeaders(stack: cdk.Stack): cloudfront.ResponseHeadersPolicy {
  return new cloudfront.ResponseHeadersPolicy(stack, 'BridgeHeaders', {
    comment: "Bridge's page: no framing, no other windows, HTTPS only, no sniffing, no referrer",
    securityHeadersBehavior: {
      contentSecurityPolicy: { contentSecurityPolicy: "frame-ancestors 'none'", override: true },
      contentTypeOptions: { override: true },
      frameOptions: { frameOption: cloudfront.HeadersFrameOption.DENY, override: true },
      referrerPolicy: { referrerPolicy: cloudfront.HeadersReferrerPolicy.NO_REFERRER, override: true },
      strictTransportSecurity: { accessControlMaxAge: cdk.Duration.days(365), override: true }
    },
    customHeadersBehavior: {
      customHeaders: [
        { header: 'Cross-Origin-Opener-Policy', value: 'same-origin', override: true },
        { header: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=()', override: true }
      ]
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
  const hashedFiles = '_app/immutable/*';
  const hashed = new s3deploy.BucketDeployment(stack, 'BridgeHashedFiles', {
    sources: [s3deploy.Source.asset(bridgeBuild)],
    destinationBucket: bucket,
    exclude: ['*'],
    include: [hashedFiles],
    prune: false,
    cacheControl: [s3deploy.CacheControl.fromString('public, max-age=31536000, immutable')]
  });
  const page = new s3deploy.BucketDeployment(stack, 'BridgePage', {
    sources: [
      s3deploy.Source.asset(bridgeBuild),
      s3deploy.Source.jsonData('config.json', {
        signInUrl: signIn.url,
        clientId: signIn.clientId,
        scopes: signIn.scopes
      })
    ],
    destinationBucket: bucket,
    exclude: [hashedFiles],
    cacheControl: [s3deploy.CacheControl.fromString('no-cache')],
    distribution,
    distributionPaths: ['/*']
  });
  // page names the hashed files, so they go first.
  page.node.addDependency(hashed);
}
