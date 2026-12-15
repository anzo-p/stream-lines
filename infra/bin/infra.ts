#!/usr/bin/env node
import 'source-map-support/register';
import * as cdk from 'aws-cdk-lib';
import { BrookEdgeStack } from '../lib/brook/edge-stack';
import { BrookStack } from '../lib/brook/main-stack';
import { GitHubStack } from '../lib/github/main-stack';
import { InfraCoreStack } from '../lib/infra-core/main-stack';
import { ParthenonStack } from '../lib/parthenon/main-stack';
import { ServicesStack } from '../lib/services/main-stack';
import { readSettings } from '../lib/settings';
import * as dotenv from 'dotenv';

dotenv.config();

const settings = readSettings();
const env = { account: settings.account, region: settings.region };

const app = new cdk.App();

new GitHubStack(app, 'StreamLines-GitHub', { env, branch: 'main', repository: 'anzo-p/stream-lines' });

const infra = new InfraCoreStack(app, 'StreamLines-Infra', { env, settings: settings.infraCore });

const parthenon = new ParthenonStack(app, 'StreamLines-Parthenon', {
  env,
  settings: settings.parthenon,
  terminationProtection: true
});

new ServicesStack(app, 'StreamLines-Services', {
  env,
  ecsCluster: infra.ecsCluster,
  parthenon,
  settings: settings.services,
  vpc: infra.vpc
});

// CloudFront takes its certificate and web ACL from us-east-1 only.
const brookEdge = new BrookEdgeStack(app, 'StreamLines-BrookEdge', {
  env: { account: settings.account, region: 'us-east-1' },
  crossRegionReferences: true,
  settings: settings.brook
});

new BrookStack(app, 'StreamLines-Brook', {
  env,
  crossRegionReferences: true,
  edge: brookEdge,
  settings: settings.brook
});
