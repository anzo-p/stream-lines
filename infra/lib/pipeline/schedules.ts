import * as cdk from 'aws-cdk-lib';
import * as scheduler from 'aws-cdk-lib/aws-scheduler';

const gatherMinute = 20;
const flooristMinute = gatherMinute + 15;
const narwhalTrainingMinute = gatherMinute + 15;
const narwhalPredictionMinute = narwhalTrainingMinute + 20;

function onWeekdays(hour: string, minute: number): scheduler.ScheduleExpression {
  return scheduler.ScheduleExpression.cron({
    hour,
    minute: `${minute}`,
    timeZone: cdk.TimeZone.AMERICA_NEW_YORK,
    weekDay: 'MON-FRI'
  });
}

export const gatherSchedules = {
  afterTheOpen: onWeekdays('9', 55),
  everySecondHour: onWeekdays('8-16/2', gatherMinute)
};

export const flooristSchedules = {
  afterTheOpen: onWeekdays('10', 5),
  everySecondHour: onWeekdays('10-16/2', flooristMinute)
};

export const narwhalSchedules: Record<string, scheduler.ScheduleExpression> = {
  weekdaily_intraday_prediction_job: onWeekdays('12-16/4', narwhalPredictionMinute),
  weekdaily_training_job: onWeekdays('12-16/4', narwhalTrainingMinute)
};

// Every day, 20 minutes after Narwhal's last prediction.
export const teardownSchedule = scheduler.ScheduleExpression.cron({
  hour: '17',
  minute: '15',
  timeZone: cdk.TimeZone.AMERICA_NEW_YORK
});
