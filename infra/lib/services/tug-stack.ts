import * as path from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as agentcore from 'aws-cdk-lib/aws-bedrockagentcore';
import * as ecrAssets from 'aws-cdk-lib/aws-ecr-assets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';

interface TugStackProps extends cdk.NestedStackProps {
  appBucket: s3.IBucket;
  parquetPrefix: string;
  databaseName: string;
  tableName: string;
  workgroupName: string;
}

export class TugStack extends cdk.NestedStack {
  readonly runtimeArn: string;

  constructor(scope: Construct, id: string, props: TugStackProps) {
    super(scope, id, props);

    const { appBucket: bucket, parquetPrefix: prefix, databaseName, tableName, workgroupName } = props;
    const modelId = 'amazon.nova-lite-v1:0';
    const runtimeName = 'tug_market_data';

    const image = new ecrAssets.DockerImageAsset(this, 'AgentImage', {
      directory: path.join(__dirname, '../../../tug'),
      exclude: ['__pycache__', '**/__pycache__'],
      platform: ecrAssets.Platform.LINUX_ARM64
    });

    const runtimeArnPattern = this.formatArn({
      service: 'bedrock-agentcore',
      resource: 'runtime',
      resourceName: runtimeName + '-*'
    });
    const role = new iam.Role(this, 'AgentRole', {
      assumedBy: new iam.ServicePrincipal('bedrock-agentcore.amazonaws.com', {
        conditions: {
          StringEquals: { 'aws:SourceAccount': this.account },
          ArnLike: { 'aws:SourceArn': runtimeArnPattern }
        }
      })
    });
    image.repository.grantPull(role);

    role.addToPolicy(
      new iam.PolicyStatement({
        actions: ['bedrock:InvokeModel'],
        resources: [
          this.formatArn({
            service: 'bedrock',
            account: '',
            resource: 'foundation-model',
            resourceName: modelId
          })
        ]
      })
    );
    role.addToPolicy(
      new iam.PolicyStatement({
        actions: [
          'athena:StartQueryExecution',
          'athena:GetQueryExecution',
          'athena:GetQueryResults',
          'athena:StopQueryExecution'
        ],
        resources: [
          this.formatArn({
            service: 'athena',
            resource: 'workgroup',
            resourceName: workgroupName
          })
        ]
      })
    );
    role.addToPolicy(
      new iam.PolicyStatement({
        actions: ['glue:GetDatabase', 'glue:GetTable', 'glue:GetPartition', 'glue:GetPartitions'],
        resources: [
          this.formatArn({ service: 'glue', resource: 'catalog' }),
          this.formatArn({ service: 'glue', resource: 'database', resourceName: databaseName }),
          this.formatArn({ service: 'glue', resource: 'table', resourceName: databaseName + '/' + tableName })
        ]
      })
    );

    const manifest = prefix + '/published/bars_30m';
    const snapshots = prefix + '/published/bars_30m_partitioned/snapshots';
    const releases = prefix + '/releases';
    const results = prefix + '/athena-results';
    role.addToPolicy(
      new iam.PolicyStatement({
        actions: ['s3:GetBucketLocation', 's3:ListBucketMultipartUploads'],
        resources: [bucket.bucketArn]
      })
    );
    role.addToPolicy(
      new iam.PolicyStatement({
        actions: ['s3:ListBucket'],
        resources: [bucket.bucketArn],
        conditions: {
          StringLike: { 's3:prefix': [manifest, manifest + '/*', snapshots + '/*', releases + '/*', results + '*'] }
        }
      })
    );
    role.addToPolicy(
      new iam.PolicyStatement({
        actions: ['s3:GetObject'],
        resources: [
          bucket.arnForObjects(manifest + '/manifest.txt'),
          bucket.arnForObjects(snapshots + '/*/partition_start=*/manifest.txt'),
          // Published manifests can reference Parquet files under either directory name.
          bucket.arnForObjects(releases + '/*/bars_30m/month=*/*.parquet'),
          bucket.arnForObjects(releases + '/*/bars_30m/partition_start=*/*.parquet'),
          bucket.arnForObjects(releases + '/*/semi_hourly_bar/partition_start=*/*.parquet'),
          bucket.arnForObjects(results + '/*')
        ]
      })
    );
    role.addToPolicy(
      new iam.PolicyStatement({
        actions: ['s3:PutObject', 's3:AbortMultipartUpload', 's3:ListMultipartUploadParts'],
        resources: [bucket.arnForObjects(results + '/*')]
      })
    );

    const logGroups = this.formatArn({
      service: 'logs',
      resource: 'log-group',
      resourceName: '/aws/bedrock-agentcore/runtimes/' + runtimeName + '-*',
      arnFormat: cdk.ArnFormat.COLON_RESOURCE_NAME
    });
    role.addToPolicy(
      new iam.PolicyStatement({
        actions: ['logs:CreateLogGroup', 'logs:DescribeLogStreams', 'logs:CreateLogStream', 'logs:PutLogEvents'],
        resources: [logGroups]
      })
    );

    const runtime = new agentcore.CfnRuntime(this, 'AgentRuntime', {
      agentRuntimeName: runtimeName,
      description: 'Answers market-data questions using published Floorist bars in Athena',
      agentRuntimeArtifact: { containerConfiguration: { containerUri: image.imageUri } },
      protocolConfiguration: 'HTTP',
      networkConfiguration: { networkMode: 'PUBLIC' },
      roleArn: role.roleArn,
      environmentVariables: {
        AWS_REGION: this.region,
        BEDROCK_MODEL_ID: modelId,
        TUG_ATHENA_DATABASE: databaseName,
        TUG_ATHENA_TABLE: tableName,
        TUG_ATHENA_WORKGROUP: workgroupName
      },
      lifecycleConfiguration: { idleRuntimeSessionTimeout: 120, maxLifetime: 900 }
    });
    runtime.node.addDependency(role);

    this.runtimeArn = runtime.attrAgentRuntimeArn;
  }
}
