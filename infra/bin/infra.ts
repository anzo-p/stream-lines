#!/usr/bin/env node
import 'source-map-support/register';
import * as cdk from 'aws-cdk-lib';
import { BudgetStack } from '../lib/budget/main-stack';
import { EdgeStack } from '../lib/experience/edge-stack';
import { ExperienceStack } from '../lib/experience/main-stack';
import { MailStack } from '../lib/experience/mail-stack';
import { GitHubStack } from '../lib/github/main-stack';
import { InfraCoreStack } from '../lib/infra-core/main-stack';
import { LakeStack } from '../lib/lake/main-stack';
import { PipelineStack } from '../lib/pipeline/main-stack';
import { readSettings } from '../lib/settings';
import * as dotenv from 'dotenv';

dotenv.config();

const settings = readSettings();
const env = { account: settings.account, region: settings.region };

const app = new cdk.App();

new GitHubStack(app, 'StreamLines-GitHub', { env, branch: 'main', repository: 'anzo-p/stream-lines' });

const infra = new InfraCoreStack(app, 'StreamLines-Infra', { env, settings: settings.infraCore });

const lake = new LakeStack(app, 'StreamLines-Lake', {
  env,
  settings: settings.lake,
  terminationProtection: true
});

new PipelineStack(app, 'StreamLines-Pipeline', {
  env,
  ecsCluster: infra.ecsCluster,
  lake,
  settings: settings.pipeline,
  vpc: infra.vpc
});

// CloudFront certificates and web ACL from us-east-1 only.
const edge = new EdgeStack(app, 'StreamLines-Edge', {
  env: { account: settings.account, region: 'us-east-1' },
  crossRegionReferences: true,
  settings: settings.brook
});

const mail = new MailStack(app, 'StreamLines-Mail', { env, settings: settings.brook });

const experience = new ExperienceStack(app, 'StreamLines-Experience', {
  env,
  crossRegionReferences: true,
  edge,
  lake,
  settings: settings.brook,
  terminationProtection: true,
  tugSettings: settings.tug
});
experience.addStackDependency(mail, 'Cognito sends sign-in codes from the domain that Mail verifies in SES');

// Budgets in us-east-1 only.
if (settings.budget.alertEmail) {
  new BudgetStack(app, 'StreamLines-Budget', {
    env: { account: settings.account, region: 'us-east-1' },
    settings: settings.budget
  });
}
