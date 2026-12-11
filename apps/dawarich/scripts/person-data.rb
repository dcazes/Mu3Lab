# One person's Dawarich for leaving for good (apps/dawarich/hooks.py), run with `bin/rails runner`
# in the app container, with Dawarich's own whole-account services:
#   export <email>          Users::ExportData's zip (points, imports, trips, visits, places, stats)
#                           copied to storage/mu3lab-exports/<id>.zip for the hooks to carry out
#   import <email> <name>   Users::ImportData from storage/mu3lab-exports/<name> (NOT_YET with no account)
#   delete <email>          Users::Destroy: the account and everything in it
#   clean <name>            removes storage/mu3lab-exports/<name>
step, email, name = ARGV
passing = Rails.root.join('storage', 'mu3lab-exports')
user = email.to_s.empty? ? nil : User.find_by('lower(email) = ?', email.to_s.strip.downcase)
case step
when 'export'
  if user.nil?
    puts 'MU3LAB_OUTPUT none=yes'
  else
    record = Users::ExportData.new(user).export
    abort 'MU3LAB_ERROR Dawarich did not finish the export' unless record&.file&.attached?
    FileUtils.mkdir_p(passing)
    target = passing.join("#{record.id}.zip")
    File.binwrite(target, record.file.download)
    # Their own export list in Dawarich doesn't keep Mu3Lab's copy.
    record.file.purge
    record.destroy
    puts "MU3LAB_OUTPUT zip=#{target.basename}"
    puts "MU3LAB_OUTPUT points=#{user.points.count}"
  end
when 'import'
  abort "MU3LAB_ERROR NOT_YET they haven't opened Dawarich yet" if user.nil?
  abort 'MU3LAB_ERROR unexpected file' unless name.to_s.match?(/\A[\w.-]+\.zip\z/)
  Users::ImportData.new(user, passing.join(name).to_s).import
  FileUtils.rm_f(passing.join(name))
  puts "MU3LAB_OUTPUT points=#{user.points.count}"
when 'delete'
  if user.nil?
    puts 'MU3LAB_OUTPUT none=yes'
  else
    Users::Destroy.new(user).call
    puts 'MU3LAB_OUTPUT deleted=yes'
  end
when 'clean'
  abort 'MU3LAB_ERROR unexpected file' unless name.to_s.match?(/\A[\w.-]+\.zip\z/) || email.to_s.match?(/\A[\w.-]+\.zip\z/)
  FileUtils.rm_f(passing.join(name || email))
  puts 'MU3LAB_OUTPUT cleaned=yes'
else
  abort 'MU3LAB_ERROR unknown step'
end
