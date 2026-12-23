import * as cdk from 'aws-cdk-lib';
import * as agentcore from 'aws-cdk-lib/aws-bedrockagentcore';
import * as ecr from 'aws-cdk-lib/aws-ecr';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import * as cr from 'aws-cdk-lib/custom-resources';
import { Construct } from 'constructs';
import { equityResearchModelsInUse } from '../conversation';
import { imageTagFromContext } from '../image-tag';
import { LakeStack } from '../lake/main-stack';
import { TugSettings } from '../settings';

export const tugRuntimeName = 'tug_equity_research';
export const tugRuntimeArnParameterName = '/stream-lines/tug/runtime-arn';

const liveSettingsParameterName = '/stream-lines/tug/live-settings';

interface TugProps {
  lake: LakeStack;
  preferences: agentcore.CfnMemory;
  settings: TugSettings;
}

export class Tug extends Construct {
  readonly runtimeArn: string;

  constructor(scope: Construct, id: string, { lake, preferences, settings }: TugProps) {
    super(scope, id);

    const stack = cdk.Stack.of(this);
    const bucket = s3.Bucket.fromBucketName(this, 'AppBucket', lake.appBucketName);
    const { allProtocolDatasetsGlueTables, databaseName, parquetPrefix: prefix, workgroupName } = lake;
    const models = equityResearchModelsInUse();
    const runtimeName = tugRuntimeName;
    const interpreter = new agentcore.CfnCodeInterpreterCustom(this, 'CodeInterpreter', {
      name: 'tug_equity_research_python',
      description: 'Isolated Python analysis of Tug query results',
      networkConfiguration: { networkMode: 'SANDBOX' }
    });

    const imageTag = imageTagFromContext(this, 'tugImageTag');
    const ecrRepository = ecr.Repository.fromRepositoryName(this, 'EcrRepository', 'stream-lines-tug');

    const runtimeArnPattern = stack.formatArn({
      resource: 'runtime',
      resourceName: runtimeName + '-*',
      service: 'bedrock-agentcore'
    });

    const role = new iam.Role(this, 'AgentRole', {
      assumedBy: new iam.ServicePrincipal('bedrock-agentcore.amazonaws.com', {
        conditions: {
          ArnLike: { 'aws:SourceArn': runtimeArnPattern },
          StringEquals: { 'aws:SourceAccount': stack.account }
        }
      })
    });

    ecrRepository.grantPull(role);

    const promptScreening = iam.Grant.addToPrincipal({
      actions: ['bedrock:InvokeGuardrailChecks'],
      conditions: { StringEquals: { 'aws:RequestedRegion': stack.region } },
      grantee: role,
      resourceArns: ['*']
    });

    const archives = allProtocolDatasetsGlueTables.map((tableName) => prefix + '/' + tableName);
    const results = prefix + '/athena-results';
    const logGroups = stack.formatArn({
      arnFormat: cdk.ArnFormat.COLON_RESOURCE_NAME,
      resource: 'log-group',
      resourceName: '/aws/bedrock-agentcore/runtimes/' + runtimeName + '-*',
      service: 'logs'
    });

    const profileStatements = Object.values(models).flatMap(({ modelId }): iam.PolicyStatementProps[] => {
      const profileArn = stack.formatArn({ service: 'bedrock', resource: 'inference-profile', resourceName: modelId });
      const foundationModelId = modelId.slice(modelId.indexOf('.') + 1);
      // A geographic profile restricts the destinations. A global profile also uses a regionless model ARN.
      const regions = modelId.startsWith('global.') ? [stack.region, ''] : ['*'];
      return [
        {
          actions: ['bedrock:InvokeModel'],
          conditions: { StringEquals: { 'aws:RequestedRegion': stack.region } },
          resources: [profileArn]
        },
        {
          actions: ['bedrock:InvokeModel'],
          resources: regions.map((region) =>
            stack.formatArn({
              account: '',
              region,
              resource: 'foundation-model',
              resourceName: foundationModelId,
              service: 'bedrock'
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
        actions: ['bedrock-agentcore:CreateEvent', 'bedrock-agentcore:RetrieveMemoryRecords'],
        resources: [preferences.attrMemoryArn]
      },
      {
        actions: ['ssm:GetParameter'],
        resources: [
          stack.formatArn({ resource: 'parameter', resourceName: liveSettingsParameterName.slice(1), service: 'ssm' })
        ]
      },
      {
        actions: [
          'athena:StartQueryExecution',
          'athena:GetQueryExecution',
          'athena:GetQueryResults',
          'athena:StopQueryExecution'
        ],
        resources: [stack.formatArn({ resource: 'workgroup', resourceName: workgroupName, service: 'athena' })]
      },
      {
        actions: ['glue:GetDatabase', 'glue:GetTable', 'glue:GetPartition', 'glue:GetPartitions'],
        resources: [
          stack.formatArn({ resource: 'catalog', service: 'glue' }),
          stack.formatArn({ resource: 'database', resourceName: databaseName, service: 'glue' }),
          ...allProtocolDatasetsGlueTables.map((tableName) =>
            stack.formatArn({ resource: 'table', resourceName: databaseName + '/' + tableName, service: 'glue' })
          )
        ]
      },
      {
        actions: ['s3:GetBucketLocation', 's3:ListBucketMultipartUploads'],
        resources: [bucket.bucketArn]
      },
      {
        actions: ['s3:ListBucket'],
        conditions: {
          StringLike: { 's3:prefix': [...archives.flatMap((archive) => [archive, archive + '/*']), results + '*'] }
        },
        resources: [bucket.bucketArn]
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
      agentRuntimeArtifact: { containerConfiguration: { containerUri: ecrRepository.repositoryUriForTag(imageTag) } },
      agentRuntimeName: runtimeName,
      description: 'Answers equity research questions from the published datasets in Athena',
      environmentVariables: {
        AWS_REGION: stack.region,
        TUG_ATHENA_WORKGROUP: workgroupName,
        TUG_CODE_INTERPRETER_ID: interpreter.attrCodeInterpreterId,
        TUG_LIVE_SETTINGS_PARAMETER: liveSettingsParameterName,
        TUG_MAX_MODEL_TURNS: settings.maxModelTurns,
        TUG_MAX_PYTHON_SESSIONS: settings.maxPythonSessions,
        TUG_MAX_QUERY_ATTEMPTS: settings.maxQueryAttempts,
        TUG_PREFERENCES_MEMORY_ID: preferences.attrMemoryId,
        TUG_PROMPT_INJECTION_THRESHOLD: settings.promptInjectionThreshold
      },
      lifecycleConfiguration: { idleRuntimeSessionTimeout: 120, maxLifetime: 3600 },
      networkConfiguration: { networkMode: 'PUBLIC' },
      protocolConfiguration: 'HTTP',
      roleArn: role.roleArn
    });
    runtime.node.addDependency(role);
    promptScreening.applyBefore(runtime);

    const runtimeLogGroupName = `/aws/bedrock-agentcore/runtimes/${runtime.attrAgentRuntimeId}-DEFAULT`;
    const runtimeLogGroupArn = stack.formatArn({
      arnFormat: cdk.ArnFormat.COLON_RESOURCE_NAME,
      resource: 'log-group',
      resourceName: runtimeLogGroupName,
      service: 'logs'
    });
    const cleanupLogGroup = new logs.LogGroup(this, 'LogCleanupFunctionLogs', {
      removalPolicy: cdk.RemovalPolicy.DESTROY,
      retention: logs.RetentionDays.ONE_WEEK
    });

    new cr.AwsCustomResource(this, 'DeleteRuntimeLogs', {
      installLatestAwsSdk: false,
      logGroup: cleanupLogGroup,
      onDelete: {
        action: 'deleteLogGroup',
        ignoreErrorCodesMatching: '^ResourceNotFoundException$',
        parameters: { logGroupName: runtimeLogGroupName },
        service: 'CloudWatchLogs'
      },
      policy: cr.AwsCustomResourcePolicy.fromSdkCalls({ resources: [runtimeLogGroupArn] }),
      resourceType: 'Custom::DeleteTugRuntimeLogs'
    });

    this.runtimeArn = runtime.attrAgentRuntimeArn;
    new ssm.StringParameter(this, 'RuntimeArnParameter', {
      parameterName: tugRuntimeArnParameterName,
      stringValue: this.runtimeArn
    });
  }
}
