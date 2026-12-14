#!/usr/bin/env node
import 'source-map-support/register';
import * as cdk from 'aws-cdk-lib';
import { GitHubStack } from '../lib/github/main-stack';
import { InfraCoreStack } from '../lib/infra-core/main-stack';
import { ServicesStack } from '../lib/services/main-stack';
import * as dotenv from 'dotenv';

dotenv.config();

const env = {
  account: process.env.AWS_ACCOUNT_ID,
  region: process.env.AWS_REGION
};

const app = new cdk.App();

new GitHubStack(app, 'StreamLines-GitHub', { env, branch: 'main', repository: 'anzo-p/stream-lines' });

const infra = new InfraCoreStack(app, 'StreamLines-Infra', { env });

new ServicesStack(app, 'StreamLines-Services', {
  env,
  ecsCluster: infra.ecsCluster,
  vpc: infra.vpc
});
