from . import webhook, telegram, slack, kafka, email, sftp, labelstudio
ADAPTERS={'webhook':webhook.send,'telegram':telegram.send,'slack':slack.send,'kafka':kafka.send,'email':email.send,'sftp':sftp.send,'labelstudio':labelstudio.send}
