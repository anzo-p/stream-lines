import { existsSync } from 'node:fs';
import { join } from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import { BrookSettings } from '../settings';
import { EdgeStack } from './edge-stack';

const bridgeBuild = join(__dirname, '../../../bridge/build');

interface BridgeProps {
  edge: EdgeStack;
  settings: BrookSettings;
  sharedDistributionProps: Partial<cloudfront.DistributionProps>;
  toBrook: cloudfront.BehaviorOptions;
}

/**
 * Bridge's page from S3, behind its own distribution at its domain, with Brook under /v1 so that the page reaches
 * Brook at its own address. The resources go straight into the stack, so that they keep their names in it.
 */
export function addBridge(
  stack: cdk.Stack,
  { edge, settings, sharedDistributionProps, toBrook }: BridgeProps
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
    comment: 'Bridge, with Brook under /v1',
    certificate: edge.bridgeCertificate,
    domainNames: [settings.bridgeDomainName],
    defaultRootObject: 'index.html',
    defaultBehavior: {
      // Listing lets S3 answer 404 for a missing file, rather than 403. CloudFront asks only for files by name.
      origin: origins.S3BucketOrigin.withOriginAccessControl(bridgeFiles, {
        originAccessLevels: [cloudfront.AccessLevel.READ, cloudfront.AccessLevel.LIST]
      }),
      allowedMethods: cloudfront.AllowedMethods.ALLOW_GET_HEAD,
      cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
      responseHeadersPolicy: bridgeHeaders(stack),
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS
    },
    additionalBehaviors: { '/v1/*': toBrook }
  });
  uploadBridge(stack, bridgeFiles, distribution);
  return distribution;
}

/** The headers that Bridge's page needs but its meta tag cannot carry. */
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

/**
 * Uploads bridge/build, when it is there. Its hashed files are kept for a year, and the rest are checked on
 * each visit. Old hashed files stay, for pages that were open during the upload. Without a build, the files
 * uploaded before stay.
 */
function uploadBridge(stack: cdk.Stack, bucket: s3.IBucket, distribution: cloudfront.IDistribution) {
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
    sources: [s3deploy.Source.asset(bridgeBuild)],
    destinationBucket: bucket,
    exclude: [hashedFiles],
    cacheControl: [s3deploy.CacheControl.fromString('no-cache')],
    distribution,
    distributionPaths: ['/*']
  });
  // The page names the hashed files, so they go first.
  page.node.addDependency(hashed);
}
