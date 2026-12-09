require 'time'
require 'digest'
require 'ipaddr'
require 'securerandom'

def filter(event)
  raw = event.get('[raw]') || {}
  xml = event.get('[winxml]') || {}
  system = xml['System'] || {}
  event.set('[event][original]', raw['System'])
  event.set('[event][kind]', 'event')
  event.set('[event][ingested]', LogStash::Timestamp.now)
  event.set('[ecs][version]', '8.17.0')
  event.set('[lab][id]', raw['lab_id'])
  event.set('message', raw['Message']) if raw['Message']
  event_id = system['EventID']
  event_id = event_id['content'] if event_id.is_a?(Hash)
  event.set('[event][code]', event_id.to_s) if event_id
  channel = system['Channel']
  provider = system.fetch('Provider', {})['Name']
  event.set('[winlog][channel]', channel) if channel
  event.set('[winlog][provider_name]', provider) if provider
  event.set('[winlog][record_id]', system['EventRecordID'].to_s)
  event.set('[host][name]', system['Computer']) if system['Computer']
  event.set('[host][name]', raw['host_name']) if raw['host_name']
  event.set('[winlog][computer_name]', system['Computer']) if system['Computer']
  event.set('[lab][role]', raw['host_role']) if raw['host_role']
  event.set('[host][os][type]', 'windows')
  timestamp = system.fetch('TimeCreated', {})['SystemTime']
  if timestamp
    event.set('@timestamp', LogStash::Timestamp.new(Time.iso8601(timestamp)))
  else
    event.tag('missing_event_timestamp')
  end
  dataset = if channel.to_s.include?('Sysmon')
              'windows.sysmon'
            elsif channel.to_s.include?('Windows Defender')
              'windows.defender'
            elsif channel == 'Security'
              'windows.security'
            elsif channel == 'Directory Service'
              'windows.directory_service'
            elsif channel == 'DNS Server' || channel.to_s.include?('DNSServer')
              'windows.dns_server'
            elsif channel == 'DFS Replication'
              'windows.dfs_replication'
            else
              'windows.operational'
            end
  event.set('[event][dataset]', dataset)
  data = {}
  event_data = xml['EventData']
  values = event_data.is_a?(Hash) ? event_data['Data'] : nil
  values = [values] unless values.nil? || values.is_a?(Array)
  (values || []).each_with_index do |item, index|
    # Classic providers also emit one unnamed Data string or an empty EventData.
    # Preserve positional values instead of raising before the document ID is set.
    name = item.is_a?(Hash) ? item['Name'] : nil
    value = item.is_a?(Hash) ? item['content'] : item
    data[name || "param#{index + 1}"] = value.to_s
  end
  event.set('[winlog][event_data]', data)
  # Some providers use UserData rather than EventData; preserve the structured
  # source alongside event.original instead of silently dropping those fields.
  event.set('[winlog][user_data]', xml['UserData']) if xml['UserData']
  mapping = {
    'Image' => '[process][executable]', 'NewProcessName' => '[process][executable]',
    'CommandLine' => '[process][command_line]', 'ParentImage' => '[process][parent][executable]',
    'ParentProcessName' => '[process][parent][executable]', 'ParentCommandLine' => '[process][parent][command_line]',
    'ProcessGuid' => '[process][entity_id]', 'ParentProcessGuid' => '[process][parent][entity_id]',
    'TargetFilename' => '[file][path]', 'QueryName' => '[dns][question][name]',
    'SubjectUserName' => '[user][name]', 'SubjectDomainName' => '[user][domain]',
    'SubjectUserSid' => '[user][id]'
  }
  mapping.merge!({'TargetUserName'=>'[user][target][name]', 'TargetDomainName'=>'[user][target][domain]',
                  'TargetSid'=>'[user][target][id]', 'TargetUserSid'=>'[user][target][id]',
                  'ObjectDN'=>'[directory][object][dn]', 'AttributeLDAPDisplayName'=>'[directory][attribute]'})
  mapping.each { |from, to| event.set(to, data[from]) if data[from] && !data[from].empty? }
  {'ProcessId'=>'[process][pid]', 'NewProcessId'=>'[process][pid]', 'ParentProcessId'=>'[process][parent][pid]',
   'SourcePort'=>'[source][port]', 'DestinationPort'=>'[destination][port]'}.each do |from,to|
    value = data[from]
    next unless value && value.match?(/\A(?:0x[0-9a-fA-F]+|[0-9]+)\z/)
    event.set(to, value.start_with?('0x') ? value.to_i(16) : value.to_i)
  end
  {'SourceIp'=>'[source][ip]', 'DestinationIp'=>'[destination][ip]', 'IpAddress'=>'[source][ip]'}.each do |from,to|
    next unless data[from]
    begin
      IPAddr.new(data[from]); event.set(to, data[from])
    rescue IPAddr::InvalidAddressError
      # Keep invalid/sentinel values in winlog.event_data only.
    end
  end
  if data['User'] && data['User'].include?('\\')
    domain, user = data['User'].split('\\', 2)
    event.set('[user][domain]', domain); event.set('[user][name]', user)
  end
  if data['Hashes']
    data['Hashes'].split(',').each do |pair|
      algorithm, hash = pair.split('=', 2)
      event.set("[process][hash][#{algorithm.downcase}]", hash) if %w[SHA256 SHA1 MD5 IMPHASH].include?(algorithm) && hash
    end
  end
  event.set('[event][category]', ['process']) if dataset == 'windows.sysmon' && %w[1 5 8 10 25].include?(event_id.to_s)
  event.set('[event][category]', ['network']) if dataset == 'windows.sysmon' && %w[3 22].include?(event_id.to_s)
  event.set('[event][category]', ['authentication']) if dataset == 'windows.security' && %w[4624 4625 4634 4648 4768 4769 4771 4776].include?(event_id.to_s)
  event.set('[event][outcome]', 'failure') if event_id.to_s == '4625' && dataset == 'windows.security'
  event.set('[event][outcome]', 'success') if event_id.to_s == '4624' && dataset == 'windows.security'
  event.set('[event][category]', ['malware']) if dataset == 'windows.defender' && %w[1116 1117 1118 1119].include?(event_id.to_s)
  event.set('[@metadata][document_id]', Digest::SHA256.hexdigest([raw['lab_id'], system['Computer'], channel, system['EventRecordID'], timestamp, raw['System']].join('|')))
  event.remove('[raw]')
  [event]
rescue => error
  event.tag('windows_normalization_failed')
  event.set('[error][message]', error.class.name)
  event.set('[@metadata][document_id]', SecureRandom.uuid)
  [event]
end
