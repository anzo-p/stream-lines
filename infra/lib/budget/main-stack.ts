import * as cdk from 'aws-cdk-lib';
import * as budgets from 'aws-cdk-lib/aws-budgets';
import { Construct } from 'constructs';
import { BudgetSettings } from '../settings';

interface BudgetStackProps extends cdk.StackProps {
  settings: BudgetSettings;
}

export class BudgetStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: BudgetStackProps) {
    super(scope, id, props);

    const { alertEmail, alertsUsd } = props.settings;
    new budgets.CfnBudget(this, 'MonthlyBudget', {
      budget: {
        budgetLimit: { amount: Math.max(...alertsUsd), unit: 'USD' },
        budgetName: 'stream-lines-monthly',
        budgetType: 'COST',
        timeUnit: 'MONTHLY',
      },
      notificationsWithSubscribers: alertsUsd.map((threshold) => ({
        notification: {
          comparisonOperator: 'GREATER_THAN',
          notificationType: 'ACTUAL',
          threshold,
          thresholdType: 'ABSOLUTE_VALUE'
        },
        subscribers: [{ address: alertEmail, subscriptionType: 'EMAIL' }]
      }))
    });
  }
}
