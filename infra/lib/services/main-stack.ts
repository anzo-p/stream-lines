import * as cdk from 'aws-cdk-lib';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
// import { AlbStack } from './alb-stack';
import { AutoTeardownStack } from './auto-teardown';
// import { BackendStack } from './backend-stack';
import { CurrentsStack } from './currents-stack';
// import { DashboardStack } from './dashboard-stack';
import { DrawdownSagemakerStack } from './drawdown-sagemaker-stack';
import { EcsTaskExecutionRole } from './ecs-task-exec-role';
import { FlooristAthenaStack } from './athena-stack';
import { GatherStack } from './gather-stack';
import { GatherTaskStack } from './gather-task-stack';
import { IngestStack } from './ingest-stack';
import { KinesisStreamsStack } from './kinesis-stack';
import { NarwhalStack } from './narwhal-stack';
import { NatGatewayStack } from './nat-gateway-stack';
import { RipplesStack } from './ripples-stack';
import { TugStack } from './tug-stack';
// import { WebSocketApiGatewayStack } from './api-gateway-stack';

interface ServicesStackProps extends cdk.StackProps {
  ecsCluster: ecs.Cluster;
  vpc: ec2.Vpc;
}

const RUN_MODES = ['full', 'core', 'budget', 'slim'] as const;
type RunMode = (typeof RUN_MODES)[number];

type RunModeDetails = {
  deployStreamingPipeline: boolean;
  runGatherAsEcsTasks: boolean;
  useOnDemand: boolean;
};

function parseRunMode(runModeStr: string | undefined): RunMode {
  if (!runModeStr) return 'core';
  if (!RUN_MODES.includes(runModeStr as RunMode)) {
    throw new Error(`Invalid runMode: ${runModeStr}. Use -c runMode=<${RUN_MODES.join('|')}>`);
  }
  return runModeStr as RunMode;
}

function runModeDetailsFor(runMode: RunMode): RunModeDetails {
  /*
    slim - only the pipeline for historical data, ecs tasks when applicable
    budget - also the streaming pipelibe for real-time qupotation and trades
    core - all services on demand
    full - also the api gateway and frontend
  */
  return {
    deployStreamingPipeline: runMode !== 'slim',
    runGatherAsEcsTasks: runMode === 'slim',
    useOnDemand: runMode !== 'budget' && runMode !== 'slim'
  };
}

export class ServicesStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: ServicesStackProps) {
    super(scope, id, props);

    const { ecsCluster, vpc } = props;

    const autoTeardownDenied = this.node.tryGetContext('autoTeardown') === 'false';
    const runModeDetails = runModeDetailsFor(parseRunMode(this.node.tryGetContext('runMode')));

    const influxSg = ec2.SecurityGroup.fromSecurityGroupId(
      this,
      'ImportedInfluxSg',
      cdk.Fn.importValue('StreamLines-Infra:InfluxSgId'),
      { mutable: true }
    );

    // const backendSg = new ec2.SecurityGroup(this, 'BackendSecurityGroup', { vpc, allowAllOutbound: true });
    const currentsSg = new ec2.SecurityGroup(this, 'CurrentsSecurityGroup', { vpc, allowAllOutbound: false });
    const gatherSg = new ec2.SecurityGroup(this, 'GatherSecurityGroup', { vpc, allowAllOutbound: false });
    const ingestSg = new ec2.SecurityGroup(this, 'IngestSecurityGroup', { vpc, allowAllOutbound: false });
    const narwhalSg = new ec2.SecurityGroup(this, 'NarwhalSecurityGroup', { vpc, allowAllOutbound: false });
    const ripplesSg = new ec2.SecurityGroup(this, 'RipplesSecurityGroup', { vpc, allowAllOutbound: false });

    [currentsSg, gatherSg, ingestSg, narwhalSg, ripplesSg].forEach((sg) => {
      sg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.tcp(443), `${sg.node.id} to internet`);
    });

    [currentsSg, gatherSg, narwhalSg, ripplesSg].forEach((sg) => {
      sg.addEgressRule(influxSg, ec2.Port.tcp(Number(process.env.INFLUXDB_SERVER_PORT!)), `${sg.node.id} to Influx`);
      influxSg.connections.allowFrom(sg, ec2.Port.tcp(Number(process.env.INFLUXDB_SERVER_PORT!)), `From ${sg.node.id}`);
    });

    gatherSg.connections.allowFrom(
      ingestSg,
      ec2.Port.tcp(Number(process.env.GATHER_SERVER_PORT!)),
      `${ingestSg.node.id} to ${gatherSg.node.id}`
    );

    const appBucket = s3.Bucket.fromBucketName(this, 'AppBucket', process.env.S3_APP_BUCKET!);

    /*
    const wsApigatewayStack = new WebSocketApiGatewayStack(this, 'ApiGatewayStack', {
      appBucket,
      acmApigwCertId: process.env.ACM_APIGW_CERT!,
      wsApiDomainName: process.env.WS_API_DOMAIN_NAME!,
      wsApiSubdomain: process.env.WS_API_SUBDOMAIN!,
      wsConnsHandlerLambdaFullPath: process.env.S3_KEY_WS_CONN_HANDLER!,
      wsConnsTableName: process.env.WS_CONNS_TABLE_NAME!
    });

    const albStack = new AlbStack(this, 'AlbStack', vpc);
    */

    const taskExecRoleStack = new EcsTaskExecutionRole(this, 'StreamLinesEcsTaskExecRole');

    new NatGatewayStack(this, 'NatGatewayStack', vpc);

    const executionRole = taskExecRoleStack.role;
    const influxOrg = process.env.INFLUXDB_INIT_ORG!;
    const influxUrl = process.env.INFLUXDB_URL!;
    const influxBucketMarketDataHistorical = process.env.INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL!;
    const influxBucketMarketDataRealtime = process.env.INFLUXDB_BUCKET_MARKET_DATA_REALTIME!;

    const gatherStack = runModeDetails.runGatherAsEcsTasks
      ? new GatherTaskStack(this, 'GatherTaskStack', {
          ecsCluster,
          executionRole,
          gatherDynamoDbTable: process.env.GATHER_DYNAMODB_TABLE_NAME!,
          influxBucketMarketDataHistorical,
          influxOrg,
          influxUrl,
          securityGroup: gatherSg,
          springProfile: process.env.GATHER_SPRING_PROFILES_ACTIVE!
        })
      : new GatherStack(this, 'GatherStack', {
          desiredCount: 1,
          ecsCluster,
          executionRole,
          gatherDynamoDbTable: process.env.GATHER_DYNAMODB_TABLE_NAME!,
          influxBucketMarketDataHistorical,
          influxOrg,
          influxUrl,
          port: Number(process.env.GATHER_SERVER_PORT!),
          runAsOndemand: runModeDetails.useOnDemand,
          securityGroup: gatherSg,
          springProfile: process.env.GATHER_SPRING_PROFILES_ACTIVE!
        });

    if (runModeDetails.deployStreamingPipeline) {
      const kinesisStack = new KinesisStreamsStack(this, 'KinesisStack', {
        appBucket,
        marketDataUpstreamName: process.env.KINESIS_MARKET_DATA_UPSTREAM!,
        resultsDownStreamName: process.env.KINESIS_RESULTS_DOWNSTREAM!,
        resultsPusherLambdaFullPath: process.env.S3_KEY_RESULTS_PUSHER!,
        // wsApiGatewayConnectionsUrl: wsApigatewayStack.wsApiGatewayConnectionsUrl,
        // wsApiGatewayStageProdArn: wsApigatewayStack.wsApiGatewayStageProdArn,
        wsConnsBySymbolIndex: process.env.WS_CONNS_BY_SYMBOL_INDEX!,
        wsConnsTableName: process.env.WS_CONNS_TABLE_NAME!
      });

      const ripplesStack = new RipplesStack(this, 'RipplesStack', {
        desiredCount: 1,
        ecsCluster,
        executionRole,
        flinkBucketName: process.env.S3_RIPPLES_BUCKET!,
        influxBucketMarketDataRealtime,
        influxOrg,
        influxUrl,
        kinesisMarketDataUpstream: kinesisStack.marketDataUpstream,
        kinesisResultsDownStream: kinesisStack.resultsDownStream,
        runAsOndemand: true,
        securityGroup: ripplesSg
      });
      ripplesStack.addDependency(kinesisStack);

      const ingestStack = new IngestStack(this, 'IngestStack', {
        desiredCount: 1,
        ecsCluster,
        executionRole,
        kinesisMarketDataUpstream: kinesisStack.marketDataUpstream,
        maxWebsocketReadsPerSec: process.env.INGEST_MAX_WS_READS_PER_SEC!,
        maxTickerCount: process.env.INGEST_MAX_TICKER_COUNT!,
        runAsOndemand: true,
        securityGroup: ingestSg,
        tickersOverride: process.env.INGEST_TICKERS_OVERRIDE!,
        topTickersApi: process.env.INGEST_TOP_TICKERS_API!
      });
      ingestStack.addDependency(gatherStack);
      ingestStack.addDependency(kinesisStack);
    }

    new CurrentsStack(this, 'CurrentsStack', {
      desiredCount: 1,
      ecsCluster,
      executionRole,
      flinkBucketName: process.env.S3_CURRENTS_BUCKET!,
      influxBucketMarketDataHistorical,
      influxMeasurement: process.env.CURRENTS_INFLUXDB_SOURCE_MEASURE!,
      influxOrg,
      influxUrl,
      runAsOndemand: runModeDetails.useOnDemand,
      securityGroup: currentsSg
    });

    /*
    const backendStack = new BackendStack(this, 'BackendStack', {
      address: process.env.BACKEND_SERVER_ADDRESS!,
      albListener: albStack.backendAlbListener,
      ecsCluster,
      executionRole,
      influxBucketMarketDataHistorical,
      influxOrg,
      influxUrl,
      port: Number(process.env.BACKEND_SERVER_PORT!),
      securityGroup: backendSg
    });
    backendStack.addDependency(wsApigatewayStack);

    // should frontend be run out of S3 via CloudFront?
    const dashboardStack = new DashboardStack(this, 'DashboardStack', {
      dashboardAlbListener: albStack.dashboardAlbListener,
      ecsCluster,
      executionRole
    });
    dashboardStack.addDependency(wsApigatewayStack);
    dashboardStack.addDependency(backendStack);
    */

    new NarwhalStack(this, 'NarwhalStack', {
      appBucket,
      ecsCluster,
      executionRole,
      drawdownModelsLatestDirname: process.env.NARWHAL_MODELS_LATEST_PATH!,
      drawdownModelsRunsDirname: process.env.NARWHAL_MODELS_RUNS_PATH!,
      drawdownTrainingDataDirname: process.env.NARWHAL_TRAINING_DATA_PATH!,
      influxBucketMarketDataHistorical,
      influxBucketMarketDataRealtime,
      influxBucketTrainingData: process.env.INFLUXDB_BUCKET_TRAINING_DATA!,
      influxOrg,
      influxUrl,
      serviceSecurityGroup: narwhalSg
    });

    new DrawdownSagemakerStack(this, 'SagemakerStack', {
      appBucket,
      modelsLatestDirname: process.env.NARWHAL_MODELS_LATEST_PATH!,
      modelsRunsDirname: process.env.NARWHAL_MODELS_RUNS_PATH!,
      trainingDirname: process.env.NARWHAL_TRAINING_DATA_PATH!,
      xgboostImage: process.env.SAGEMAKER_XGBOOST_IMAGE!
    });

    const flooristAthena = new FlooristAthenaStack(this, 'FlooristAthenaStack', {
      appBucket,
      parquetPath: process.env.FLOORIST_PARQUET_PATH ?? 'parquet'
    });

    const tug = new TugStack(this, 'TugStack', {
      appBucket,
      parquetPrefix: flooristAthena.parquetPrefix,
      databaseName: flooristAthena.databaseName,
      tableName: flooristAthena.tableName,
      workgroupName: flooristAthena.workgroupName
    });
    tug.addDependency(flooristAthena);

    new cdk.CfnOutput(this, 'FlooristManifestPublisherPolicyArn', { value: flooristAthena.manifestPublisherPolicyArn });
    new cdk.CfnOutput(this, 'TugRuntimeArn', { value: tug.runtimeArn });

    if (!autoTeardownDenied) {
      new AutoTeardownStack(this, 'AutoTeardownStack', {
        targetStackName: cdk.Stack.of(this).stackName,
        targetStackArn: cdk.Stack.of(this).stackId
      });
    }
  }
}
