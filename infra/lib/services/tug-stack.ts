import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as agentcore from 'aws-cdk-lib/aws-bedrockagentcore';
import * as ecr from 'aws-cdk-lib/aws-ecr';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import * as cr from 'aws-cdk-lib/custom-resources';
import { Construct } from 'constructs';
import { TugSettings } from '../settings';

export const tugRuntimeName = 'tug_market_data';
export const tugRuntimeArnParameterName = '/stream-lines/tug/runtime-arn';

const tugModelsFile = join(__dirname, '../../../tug/models.json');

type TugModel = {
  model_id: string;
  max_tokens: number;
  temperature?: number;
  calls_per_minute?: number;
  cache_prompt?: boolean;
};
type TugModels = { default: string; models: Record<string, TugModel> };

/** The models Tug may use, by alias, and the alias it uses when a request names none. */
function tugModels(): TugModels {
  const listing = JSON.parse(readFileSync(tugModelsFile, 'utf8')) as TugModels;
  const problems = Object.entries(listing.models ?? {})
    .filter(([, model]) => typeof model.model_id !== 'string' || !Number.isInteger(model.max_tokens))
    .map(([alias]) => `${alias} needs a model_id and a whole number of max_tokens`);
  if (!listing.models || !(listing.default in listing.models)) {
    problems.push(`default ${listing.default} must be one of the models`);
  }
  if (problems.length > 0) {
    throw new Error(`${tugModelsFile}: ${problems.join('; ')}`);
  }
  return listing;
}

interface TugStackProps extends cdk.NestedStackProps {
  appBucket: s3.IBucket;
  parquetPrefix: string;
  databaseName: string;
  allProtocolDatasetsGlueTables: string[];
  settings: TugSettings;
  workgroupName: string;
}

export class TugStack extends cdk.NestedStack {
  readonly runtimeArn: string;

  constructor(scope: Construct, id: string, props: TugStackProps) {
    super(scope, id, props);

    const {
      appBucket: bucket,
      parquetPrefix: prefix,
      databaseName,
      allProtocolDatasetsGlueTables,
      settings,
      workgroupName
    } = props;
    const { default: defaultModel, models: modelProfiles } = tugModels();
    const runtimeName = tugRuntimeName;
    const interpreter = new agentcore.CfnCodeInterpreterCustom(this, 'CodeInterpreter', {
      name: 'tug_market_data_python',
      description: 'Isolated Python analysis of Tug query results',
      networkConfiguration: { networkMode: 'SANDBOX' }
    });

    // AgentCore keeps the image it started with, so an update in place needs another tag than latest.
    const imageTag = this.node.tryGetContext('tugImageTag') ?? 'latest';
    const ecrRepository = ecr.Repository.fromRepositoryName(this, 'EcrRepository', 'stream-lines-tug');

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

    ecrRepository.grantPull(role);

    const promptScreening = iam.Grant.addToPrincipal({
      grantee: role,
      actions: ['bedrock:InvokeGuardrailChecks'],
      resourceArns: ['*'],
      conditions: { StringEquals: { 'aws:RequestedRegion': this.region } }
    });

    // Floorist's archive root for each table.
    const archives = allProtocolDatasetsGlueTables.map((tableName) => prefix + '/' + tableName);
    const results = prefix + '/athena-results';
    const logGroups = this.formatArn({
      service: 'logs',
      resource: 'log-group',
      resourceName: '/aws/bedrock-agentcore/runtimes/' + runtimeName + '-*',
      arnFormat: cdk.ArnFormat.COLON_RESOURCE_NAME
    });

    const profileStatements = Object.values(modelProfiles).flatMap(({ model_id }): iam.PolicyStatementProps[] => {
      const profileArn = this.formatArn({ service: 'bedrock', resource: 'inference-profile', resourceName: model_id });
      const foundationModelId = model_id.slice(model_id.indexOf('.') + 1);
      // A geographic profile restricts the destinations. A global profile also uses a regionless model ARN.
      const regions = model_id.startsWith('global.') ? [this.region, ''] : ['*'];
      return [
        {
          actions: ['bedrock:InvokeModel'],
          resources: [profileArn],
          conditions: { StringEquals: { 'aws:RequestedRegion': this.region } }
        },
        {
          actions: ['bedrock:InvokeModel'],
          resources: regions.map((region) =>
            this.formatArn({
              service: 'bedrock',
              region,
              account: '',
              resource: 'foundation-model',
              resourceName: foundationModelId
            })
          ),
          conditions: { ArnEquals: { 'bedrock:InferenceProfileArn': profileArn } }
        }
      ];
    });

    const statements: iam.PolicyStatementProps[] = [
      ...profileStatements,
      {
        actions: [
          'bedrock-agentcore:StartCodeInterpreterSession',
          'bedrock-agentcore:InvokeCodeInterpreter',
          'bedrock-agentcore:StopCodeInterpreterSession'
        ],
        resources: [interpreter.attrCodeInterpreterArn]
      },
      {
        actions: [
          'athena:StartQueryExecution',
          'athena:GetQueryExecution',
          'athena:GetQueryResults',
          'athena:StopQueryExecution'
        ],
        resources: [this.formatArn({ service: 'athena', resource: 'workgroup', resourceName: workgroupName })]
      },
      {
        actions: ['glue:GetDatabase', 'glue:GetTable', 'glue:GetPartition', 'glue:GetPartitions'],
        resources: [
          this.formatArn({ service: 'glue', resource: 'catalog' }),
          this.formatArn({ service: 'glue', resource: 'database', resourceName: databaseName }),
          ...allProtocolDatasetsGlueTables.map((tableName) =>
            this.formatArn({ service: 'glue', resource: 'table', resourceName: databaseName + '/' + tableName })
          )
        ]
      },
      {
        actions: ['s3:GetBucketLocation', 's3:ListBucketMultipartUploads'],
        resources: [bucket.bucketArn]
      },
      {
        actions: ['s3:ListBucket'],
        resources: [bucket.bucketArn],
        conditions: {
          StringLike: { 's3:prefix': [...archives.flatMap((archive) => [archive, archive + '/*']), results + '*'] }
        }
      },
      {
        actions: ['s3:GetObject'],
        resources: archives.flatMap((archive) => [
          bucket.arnForObjects(archive + '/manifest.txt'),
          bucket.arnForObjects(archive + '/snapshots/*/partition_start=*/manifest.txt'),
          bucket.arnForObjects(archive + '/releases/*/partition_start=*/*.parquet')
        ])
      },
      {
        actions: ['s3:GetObject', 's3:PutObject', 's3:AbortMultipartUpload', 's3:ListMultipartUploadParts'],
        resources: [bucket.arnForObjects(results + '/*')]
      },
      {
        actions: ['logs:CreateLogGroup', 'logs:DescribeLogStreams', 'logs:CreateLogStream', 'logs:PutLogEvents'],
        resources: [logGroups]
      }
    ];
    for (const statement of statements) {
      role.addToPolicy(new iam.PolicyStatement(statement));
    }

    const runtime = new agentcore.CfnRuntime(this, 'AgentRuntime', {
      agentRuntimeName: runtimeName,
      description: 'Answers market-data questions using published Floorist price aggregates in Athena',
      agentRuntimeArtifact: { containerConfiguration: { containerUri: ecrRepository.repositoryUriForTag(imageTag) } },
      protocolConfiguration: 'HTTP',
      networkConfiguration: { networkMode: 'PUBLIC' },
      roleArn: role.roleArn,
      environmentVariables: {
        AWS_REGION: this.region,
        TUG_ATHENA_WORKGROUP: workgroupName,
        TUG_BEDROCK_MODELS: JSON.stringify(modelProfiles),
        TUG_CODE_INTERPRETER_ID: interpreter.attrCodeInterpreterId,
        TUG_DEFAULT_MODEL: defaultModel,
        TUG_MAX_MODEL_TURNS: settings.maxModelTurns,
        TUG_MAX_PYTHON_SESSIONS: settings.maxPythonSessions,
        TUG_MAX_QUERY_ATTEMPTS: settings.maxQueryAttempts,
        TUG_PROMPT_INJECTION_THRESHOLD: settings.promptInjectionThreshold
      },
      lifecycleConfiguration: { idleRuntimeSessionTimeout: 120, maxLifetime: 3600 }
    });
    runtime.node.addDependency(role);
    promptScreening.applyBefore(runtime);

    const runtimeLogGroupName = `/aws/bedrock-agentcore/runtimes/${runtime.attrAgentRuntimeId}-DEFAULT`;
    const runtimeLogGroupArn = this.formatArn({
      service: 'logs',
      resource: 'log-group',
      resourceName: runtimeLogGroupName,
      arnFormat: cdk.ArnFormat.COLON_RESOURCE_NAME
    });
    const cleanupLogGroup = new logs.LogGroup(this, 'LogCleanupFunctionLogs', {
      removalPolicy: cdk.RemovalPolicy.DESTROY,
      retention: logs.RetentionDays.ONE_WEEK
    });

    new cr.AwsCustomResource(this, 'DeleteRuntimeLogs', {
      resourceType: 'Custom::DeleteTugRuntimeLogs',
      onDelete: {
        service: 'CloudWatchLogs',
        action: 'deleteLogGroup',
        parameters: { logGroupName: runtimeLogGroupName },
        ignoreErrorCodesMatching: '^ResourceNotFoundException$'
      },
      policy: cr.AwsCustomResourcePolicy.fromSdkCalls({ resources: [runtimeLogGroupArn] }),
      logGroup: cleanupLogGroup,
      installLatestAwsSdk: false
    });

    this.runtimeArn = runtime.attrAgentRuntimeArn;
    new ssm.StringParameter(this, 'RuntimeArnParameter', {
      parameterName: tugRuntimeArnParameterName,
      stringValue: this.runtimeArn
    });
  }
}
