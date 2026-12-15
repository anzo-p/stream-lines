import * as cdk from 'aws-cdk-lib';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { AutoTeardownStack } from './auto-teardown';
import { BeaconsStack } from './beacons-stack';
import { CurrentsStack } from './currents-stack';
import { DrawdownSagemakerStack } from './drawdown-sagemaker-stack';
import { FlooristStack } from './floorist-stack';
import { GatherStack } from './gather-stack';
import { GatherTaskStack } from './gather-task-stack';
import { IngestStack } from './ingest-stack';
import { KinesisStreamsStack } from './kinesis-stack';
import { NarwhalStack } from './narwhal-stack';
import { NatGatewayStack } from './nat-gateway-stack';
import { RipplesStack } from './ripples-stack';
import { TugStack } from './tug-stack';
import { ParthenonStack } from '../parthenon/main-stack';
import { ServicesSettings } from '../settings';

interface ServicesStackProps extends cdk.StackProps {
  ecsCluster: ecs.Cluster;
  parthenon: ParthenonStack;
  settings: ServicesSettings;
  vpc: ec2.Vpc;
}

const RUN_MODES = ['core', 'budget', 'slim'] as const;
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
    budget - also the streaming pipeline for real-time quotations and trades
    core - all services on demand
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

    const { ecsCluster, parthenon, settings, vpc } = props;

    const autoTeardownDenied = this.node.tryGetContext('autoTeardown') === 'false';
    const runModeDetails = runModeDetailsFor(parseRunMode(this.node.tryGetContext('runMode')));

    const influxSg = ec2.SecurityGroup.fromSecurityGroupId(
      this,
      'ImportedInfluxSg',
      cdk.Fn.importValue('StreamLines-Infra:InfluxSgId'),
      { mutable: true }
    );

    const beaconsSg = new ec2.SecurityGroup(this, 'BeaconsSecurityGroup', { vpc, allowAllOutbound: false });
    const currentsSg = new ec2.SecurityGroup(this, 'CurrentsSecurityGroup', { vpc, allowAllOutbound: false });
    const flooristSg = new ec2.SecurityGroup(this, 'FlooristSecurityGroup', { vpc, allowAllOutbound: false });
    const gatherSg = new ec2.SecurityGroup(this, 'GatherSecurityGroup', { vpc, allowAllOutbound: false });
    const ingestSg = new ec2.SecurityGroup(this, 'IngestSecurityGroup', { vpc, allowAllOutbound: false });
    const narwhalSg = new ec2.SecurityGroup(this, 'NarwhalSecurityGroup', { vpc, allowAllOutbound: false });
    const ripplesSg = new ec2.SecurityGroup(this, 'RipplesSecurityGroup', { vpc, allowAllOutbound: false });

    [beaconsSg, currentsSg, flooristSg, gatherSg, ingestSg, narwhalSg, ripplesSg].forEach((sg) => {
      sg.addEgressRule(ec2.Peer.anyIpv4(), ec2.Port.tcp(443), `${sg.node.id} to internet`);
    });

    [currentsSg, flooristSg, gatherSg, narwhalSg, ripplesSg].forEach((sg) => {
      sg.addEgressRule(influxSg, ec2.Port.tcp(settings.influx.port), `${sg.node.id} to Influx`);
      influxSg.connections.allowFrom(sg, ec2.Port.tcp(settings.influx.port), `From ${sg.node.id}`);
    });

    gatherSg.connections.allowFrom(
      ingestSg,
      ec2.Port.tcp(settings.gatherServerPort),
      `${ingestSg.node.id} to ${gatherSg.node.id}`
    );

    const appBucket = s3.Bucket.fromBucketName(this, 'AppBucket', settings.appBucketName);

    new NatGatewayStack(this, 'NatGatewayStack', vpc);

    const influxOrg = settings.influx.org;
    const influxUrl = settings.influx.url;
    const influxBucketMarketDataHistorical = settings.influx.historicalBucket;
    const influxBucketMarketDataRealtime = settings.influx.realtimeBucket;

    const gatherStack = runModeDetails.runGatherAsEcsTasks
      ? new GatherTaskStack(this, 'GatherTaskStack', {
          ecsCluster,
          gatherDynamoDbTable: settings.gatherDynamoDbTableName,
          influxBucketMarketDataHistorical,
          influxOrg,
          influxUrl,
          securityGroup: gatherSg,
          springProfile: settings.gatherSpringProfile
        })
      : new GatherStack(this, 'GatherStack', {
          desiredCount: 1,
          ecsCluster,
          gatherDynamoDbTable: settings.gatherDynamoDbTableName,
          influxBucketMarketDataHistorical,
          influxOrg,
          influxUrl,
          port: settings.gatherServerPort,
          runAsOndemand: runModeDetails.useOnDemand,
          securityGroup: gatherSg,
          springProfile: settings.gatherSpringProfile
        });

    if (runModeDetails.deployStreamingPipeline) {
      const kinesisStack = new KinesisStreamsStack(this, 'KinesisStack', {
        marketDataUpstreamName: settings.kinesisMarketDataUpstreamName
      });

      const ripplesStack = new RipplesStack(this, 'RipplesStack', {
        desiredCount: 1,
        ecsCluster,
        flinkBucketName: settings.ripplesFlinkBucketName,
        influxBucketMarketDataRealtime,
        influxOrg,
        influxUrl,
        kinesisMarketDataUpstream: kinesisStack.marketDataUpstream,
        runAsOndemand: true,
        securityGroup: ripplesSg
      });
      ripplesStack.addDependency(kinesisStack);

      const ingestStack = new IngestStack(this, 'IngestStack', {
        desiredCount: 1,
        ecsCluster,
        kinesisMarketDataUpstream: kinesisStack.marketDataUpstream,
        maxWebsocketReadsPerSec: settings.ingestMaxWebsocketReadsPerSec,
        maxTickerCount: settings.ingestMaxTickerCount,
        runAsOndemand: true,
        securityGroup: ingestSg,
        tickersOverride: settings.ingestTickersOverride,
        topTickersApi: settings.ingestTopTickersApi
      });
      ingestStack.addDependency(gatherStack);
      ingestStack.addDependency(kinesisStack);
    }

    new CurrentsStack(this, 'CurrentsStack', {
      desiredCount: 1,
      ecsCluster,
      flinkBucketName: settings.currentsFlinkBucketName,
      influxBucketMarketDataHistorical,
      influxMeasurement: settings.currentsInfluxSourceMeasurement,
      influxOrg,
      influxUrl,
      runAsOndemand: runModeDetails.useOnDemand,
      securityGroup: currentsSg
    });

    new NarwhalStack(this, 'NarwhalStack', {
      appBucket,
      ecsCluster,
      drawdownModelsLatestDirname: settings.narwhalModelsLatestPath,
      drawdownModelsRunsDirname: settings.narwhalModelsRunsPath,
      drawdownTrainingDataDirname: settings.narwhalTrainingDataPath,
      influxBucketMarketDataHistorical,
      influxBucketMarketDataRealtime,
      influxBucketTrainingData: settings.influx.trainingDataBucket,
      influxOrg,
      influxUrl,
      securityGroup: narwhalSg
    });

    new DrawdownSagemakerStack(this, 'SagemakerStack', {
      appBucket,
      modelsLatestDirname: settings.narwhalModelsLatestPath,
      modelsRunsDirname: settings.narwhalModelsRunsPath,
      trainingDirname: settings.narwhalTrainingDataPath
    });

    new FlooristStack(this, 'FlooristStack', {
      appBucket,
      ecsCluster,
      influxBucketMarketDataHistorical,
      influxOrg,
      influxUrl,
      parthenon,
      securityGroup: flooristSg
    });

    new BeaconsStack(this, 'BeaconsStack', {
      appBucket,
      ecsCluster,
      parthenon,
      securityGroup: beaconsSg
    });

    const tug = new TugStack(this, 'TugStack', {
      appBucket,
      parquetPrefix: parthenon.parquetPrefix,
      databaseName: parthenon.databaseName,
      allProtocolDatasetsGlueTables: parthenon.allProtocolDatasetsGlueTables,
      settings: settings.tug,
      workgroupName: parthenon.workgroupName
    });

    new cdk.CfnOutput(this, 'TugRuntimeArn', { value: tug.runtimeArn });

    if (!autoTeardownDenied) {
      new AutoTeardownStack(this, 'AutoTeardownStack', {
        targetStackName: cdk.Stack.of(this).stackName,
        targetStackArn: cdk.Stack.of(this).stackId
      });
    }
  }
}
